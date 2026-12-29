"""Command dispatch; CLI parameters are already validated."""
from __future__ import annotations

from contextlib import nullcontext
import importlib
import uuid

from krita_relay.contract.wire import protocol
from .domain_helpers import GUARDED_COMMANDS, RECOLOR_COMMANDS, document_summary, require_document_id, resolve_ref_rect
from .envelope import DetailedOpError
from .ops_client import OpsClient
from .paths import PixelCleanupError, cache_dir, gc_views, prepare_paths, private_file

_DOMAIN_MODULES = frozenset({"adjust", "annotate", "canvas", "geometry", "layer", "retouch"})


def _preflight_failure(target, phase, *, reason=None):
    raw = {"reason": reason} if reason is not None else None
    failed = protocol.write_details(raw, fallback="not_applied", phase=phase,
                                    document_id=target.get("document_id"))
    return dict(failed, op_id=None, business_sent=False)


def _require_fast_png(bridge):
    features = bridge.handshake().get("features")
    if not isinstance(features, list) or "fast_png_v1" not in features:
        raise protocol.OpError(
            protocol.PROTOCOL_MISMATCH,
            "Fast PNG export requires an updated Bridge. Run krita-relay bridge install and restart Krita.",
        )


def _require_save_copy(bridge):
    features = bridge.handshake().get("features")
    if not isinstance(features, list) or "save_copy_v1" not in features:
        raise protocol.OpError(
            protocol.PROTOCOL_MISMATCH,
            "Saving a .kra copy requires an updated Bridge. Run krita-relay bridge install and restart Krita.",
        )


def _require_recolor_geometry(bridge):
    features = bridge.handshake().get("features")
    if not isinstance(features, list) or "recolor_geometry_v1" not in features:
        raise protocol.OpError(
            protocol.PROTOCOL_MISMATCH,
            "Batch geometry after recoloring requires an updated Bridge. Run krita-relay bridge install and restart Krita.",
        )


def execute(domain, command, params, *, request_id, deadline_mono, config, options, client=None):
    protocol.remaining(deadline_mono)
    with OpsClient(request_id, deadline_mono) if client is None else nullcontext(client) as bridge:
        target = {"document_id": options.get("doc")}
        if (domain, command) == ("cli", "batch"):
            return _batch(params["steps"], bridge, target, request_id, deadline_mono, config)
        if (domain, command) == ("cli", "status"):
            result = bridge.call("status")
            if options.get("doc_info") or options.get("doc"):
                info = bridge.call("doc.info", target)
                state = bridge.call("undo.state", {"document_id": info["document_id"]})
                result = {**result, "document_id": info["document_id"], "document": info,
                          "undo": state}
            return result
        if (domain, command) == ("canvas", "+view"):
            return _view(params, bridge, target, options.get("layer"), config, deadline_mono)
        if domain in _DOMAIN_MODULES:
            module = importlib.import_module(f".{domain}", __package__)
            try:
                extra = {"config": config} if domain == "canvas" else {}
                result = module.execute(command, params, bridge=bridge, target=target,
                                        layer=options.get("layer"), deadline_mono=deadline_mono, **extra)
                if domain == "adjust" and command in RECOLOR_COMMANDS:
                    check = result.pop("export_check", None)
                    if params.get("_with_export_check") and result.get("changed_pixels") != 0:
                        options["export_checks"].append(check)
                elif domain == "geometry" and params.get("_recolor_checks"):
                    updated = result.pop("export_checks", None)
                    if isinstance(updated, list):
                        options["export_checks"][:] = updated
                    else:
                        options["export_check_failed"] = True
                return result
            except PixelCleanupError as exc:
                evidence = getattr(bridge, "last_write", None)
                if evidence is not None:
                    exc.details = dict(evidence, phase="cleanup")
                raise
        if domain == "file":
            if command == "+export" and params.get("fast_png"):
                try:
                    _require_fast_png(bridge)
                except protocol.OpError as exc:
                    reason = exc.details.get("reason") if isinstance(exc.details, dict) else None
                    exc.details = _preflight_failure(target, "prepare_export", reason=reason)
                    raise
            elif command == "+save-copy":
                try:
                    _require_save_copy(bridge)
                except protocol.OpError as exc:
                    reason = exc.details.get("reason") if isinstance(exc.details, dict) else None
                    exc.details = _preflight_failure(target, "prepare_save_copy", reason=reason)
                    raise
            wire_op = "doc." + command[1:].replace("-", "_")
            result = bridge.call(wire_op, params if command == "+open" else {**target, **params})
            if command == "+open":
                try:
                    require_document_id(result.get("document_id"))
                except protocol.OpError as exc:
                    evidence = getattr(bridge, "last_write", None)
                    exc.details = (
                        dict(evidence, phase="bind_document") if isinstance(evidence, dict)
                        else dict(outcome="applied", phase="bind_document", document_id=None,
                                  created_uuids=[], confirmed_undo_steps=0, last_action_unknown=False,
                                  undo_steps_unknown=False, op_id=None, business_sent=True)
                    )
                    raise
            return result
        if domain == "undo" and command in ("+undo", "+redo"):
            result = bridge.call("undo." + command[1:], {**target, **params})
            return {"document_id": result["document_id"], "performed": result["performed"],
                    "undo_command": result["undo"]["command"] if result["undo"]["available"] else None,
                    "summary": f"{command[1:].capitalize()} performed {result['performed']} step(s)"}
    raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Unsupported command")


def _batch(steps, bridge, target, request_id, deadline_mono, config):
    # Check before even opening a document, without loading image libraries for unrelated batches.
    last_export = max((i for i, step in enumerate(steps, 1)
                       if (step["domain"], step["command"]) == ("file", "+export")), default=0)
    seen_recolor = checked_source = checked_png = checked_save_copy = checked_geom = False
    for index, step in enumerate(steps, 1):
        try:
            if step["command"] in GUARDED_COMMANDS:
                recolor = step["command"] in RECOLOR_COMMANDS
                if not checked_source or (recolor and not seen_recolor):
                    from .effects import _require_patch_support

                    phase = "prepare_patch"
                    _require_patch_support(bridge, recolor=recolor, with_export_check=recolor and index < last_export)
                    checked_source = True
                seen_recolor |= recolor
            elif (not checked_png and (step["domain"], step["command"]) == ("file", "+export")
                  and step["params"].get("fast_png")):
                phase = "prepare_export"
                _require_fast_png(bridge)
                checked_png = True
            elif not checked_save_copy and (step["domain"], step["command"]) == ("file", "+save-copy"):
                phase = "prepare_save_copy"
                _require_save_copy(bridge)
                checked_save_copy = True
            elif seen_recolor and index < last_export and step["domain"] == "geometry":
                phase = "prepare_export"
                if step["command"] in ("+crop", "+resize-canvas"):
                    if not checked_geom:
                        _require_recolor_geometry(bridge)
                        checked_geom = True
                elif step["command"] in ("+scale", "+orient"):
                    raise protocol.OpError(
                        protocol.UNSUPPORTED_OPERATION,
                        f"Cannot verify batch export after recoloring and {step['command']}; "
                        f"place {step['command']} before recoloring or export separately after inspecting the composite.",
                    )
        except protocol.OpError as exc:
            reason = exc.details.get("reason") if isinstance(exc.details, dict) else None
            failed = _preflight_failure(target, phase, reason=reason)
            details = dict(document_id=failed["document_id"], failed_step=index, completed=0,
                           results=[], undo_steps=0, confirmed_undo_steps=0, undo_steps_unknown=False,
                           failed_effect=failed)
            raise DetailedOpError(exc.code, f"Batch preflight for step {index} ({step['command']}) failed. {exc.message}",
                                  details=details) from None

    first = steps[0]
    opening = (first["domain"], first["command"]) == ("file", "+open")
    doc_id = None
    results = []
    composite_pending = False
    diff_blocked = False
    export_checks = []
    undo_steps = 0
    confirmed, incomplete = 0, False
    for index, step in enumerate(steps, 1):
        if hasattr(bridge, "last_write"):
            bridge.last_write = None
        try:
            if index == 1 and not opening:
                doc_id = document_summary(bridge, target, id_only=True)["document_id"]
            if composite_pending and (step["domain"], step["command"]) == ("file", "+export"):
                raise protocol.OpError(
                    protocol.OPERATION_FAILED,
                    "Export stopped. Inspect the full composite, then export separately.",
                    details=protocol.write_details(None, fallback="not_applied", phase="check_composite",
                                                   document_id=doc_id),
                )
            if diff_blocked and (step["domain"], step["command"]) == ("file", "+export"):
                raise protocol.OpError(
                    protocol.OPERATION_FAILED,
                    "Export stopped because canvas +diff did not pass. Inspect the canvas before exporting separately.",
                    details=protocol.write_details(None, fallback="not_applied", phase="check_diff",
                                                   document_id=doc_id),
                )
            params = step["params"]
            tracked = index < last_export and step["domain"] == "adjust" and step["command"] in RECOLOR_COMMANDS
            if tracked:
                params = {**params, "_with_export_check": True}
            if (not composite_pending and export_checks and index < last_export and step["domain"] == "geometry"
                    and step["command"] in ("+crop", "+resize-canvas")):
                params = {**params, "_recolor_checks": list(export_checks)}
            if export_checks and (step["domain"], step["command"]) == ("file", "+export"):
                params = {**params, "recolor_checks": export_checks}
            options = {"doc": doc_id, "layer": step["layer"], "export_checks": export_checks}
            result = execute(step["domain"], step["command"], params, client=bridge,
                             options=options,
                             request_id=request_id,
                             deadline_mono=deadline_mono, config=config)
            if options.get("export_check_failed"):
                composite_pending = True
        except (protocol.OpError, OSError, ValueError, OverflowError) as exc:
            code = exc.code if isinstance(exc, protocol.OpError) else protocol.OPERATION_FAILED
            message = exc.message if isinstance(exc, protocol.OpError) else "Local processing failed"
            failed = getattr(exc, "details", None) or getattr(bridge, "last_write", None)
            if doc_id is None and not opening:
                # Initial document resolution cannot have sent a batch edit.
                reason = failed.get("reason") if isinstance(failed, dict) else None
                failed = protocol.write_details({"reason": reason} if reason else None, fallback="not_applied",
                                                phase="prepare", document_id=target.get("document_id"))
            elif not failed or "outcome" not in failed:
                failed = protocol.write_details(None, fallback="not_applied", phase="prepare", document_id=doc_id)
            failed = {"op_id": None, "business_sent": False, **failed}
            details = dict(document_id=doc_id or failed.get("document_id"), failed_step=index,
                           completed=len(results), results=results, undo_steps=undo_steps,
                           confirmed_undo_steps=confirmed + failed["confirmed_undo_steps"],
                           undo_steps_unknown=incomplete or failed["undo_steps_unknown"],
                           failed_effect=failed)
            raise DetailedOpError(code, f"Batch step {index} ({step['domain']} {step['command']}): {message}",
                                  details=details) from None
        if doc_id is None:
            doc_id = result["document_id"]
        results.append(result)
        if (tracked and result.get("changed_pixels") != 0
                and (result.get("composite_check_required") is not False
                     or not export_checks or not isinstance(export_checks[-1], dict))):
            composite_pending = True
        if (step["domain"], step["command"]) == ("canvas", "+diff") and result.get("verdict") in ("fail", "partial"):
            diff_blocked = True
        undo_steps += result.get("undo_steps", 0)
        evidence = getattr(bridge, "last_write", None)
        if evidence:
            confirmed += evidence["confirmed_undo_steps"]
            incomplete |= evidence["undo_steps_unknown"]
        elif result.get("undo_steps", 0):
            incomplete = True
    return {"document_id": doc_id, "completed": len(results), "results": results, "undo_steps": undo_steps}


def _view(params, bridge, target, layer, config, deadline_mono):
    from .imaging import coords

    wire_region = None
    wire_regions = None
    if params["region"] is not None or params["regions"] is not None:
        ref_rect, target = resolve_ref_rect(bridge, target, params)
        try:
            if params["region"] is not None:
                region = params["region"]
                rx, ry, rw, rh = coords.resolve_rect(
                    region["x"], region["y"], region["width"], region["height"],
                    coord_space=params["coord_space"], ref_rect=ref_rect)
                wire_region = {"x": rx, "y": ry, "width": rw, "height": rh}
            else:
                wire_regions = []
                for item in params["regions"]:
                    rx, ry, rw, rh = coords.resolve_rect(
                        item["x"], item["y"], item["width"], item["height"],
                        coord_space=params["coord_space"], ref_rect=ref_rect)
                    entry = {"x": rx, "y": ry, "width": rw, "height": rh}
                    if item["label"] is not None:
                        entry["label"] = item["label"]
                    wire_regions.append(entry)
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
    protocol.remaining(deadline_mono)
    prepare_paths()
    gc_views(config, reserve=1)
    name = uuid.uuid4().hex
    pending = cache_dir() / "views" / f".pending-{name}.png"
    complete = cache_dir() / "views" / f"view-{name}.png"
    render_params = {
        **target,
        "max_size": params["max_size"],
        "grid": params["grid"],
        "show_selection": params["show_selection"],
        "backdrop": params["backdrop"],
        "out_path": str(pending),
    }
    if wire_region is not None:
        render_params["region"] = wire_region
    elif wire_regions is not None:
        render_params["regions"] = wire_regions
    if layer is not None:
        render_params["layer"] = layer
    try:
        rendered = bridge.call("doc.render", render_params)
        if wire_regions is not None and "panels" not in rendered:
            raise protocol.OpError(
                protocol.PROTOCOL_MISMATCH,
                "Multi-region previews require the updated Bridge. Run krita-relay bridge install and restart Krita.",
            )
        private_file(pending)
        pending.replace(complete)
    finally:
        pending.unlink(missing_ok=True)
    if wire_regions is not None:
        return {
            "document_id": rendered["document_id"],
            "image_path": str(complete),
            "width": rendered["image_width"],
            "height": rendered["image_height"],
            "has_grid": rendered.get("has_grid", params["grid"]),
            "selection_shown": rendered.get("selection_shown", False),
            "backdrop": rendered.get("backdrop", params["backdrop"]),
            "layer": rendered.get("layer"),
            "panels": rendered["panels"],
        }
    scale_x = rendered.get("scale_x", rendered["scale"])
    scale_y = rendered.get("scale_y", rendered["scale"])
    return {
        "document_id": rendered["document_id"],
        "image_path": str(complete),
        "width": rendered["image_width"],
        "height": rendered["image_height"],
        "region": rendered["region"],
        "scale": rendered["scale"],
        "scale_x": scale_x,
        "scale_y": scale_y,
        "has_grid": rendered.get("has_grid", params["grid"]),
        "selection_shown": rendered.get("selection_shown", False),
        "backdrop": rendered.get("backdrop", params["backdrop"]),
        "layer": rendered.get("layer"),
    }
