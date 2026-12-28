"""Shared write-op helpers: path safety, node lookup, placement, scratch docs, and results."""
from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
from pathlib import Path

from ..node_wrappers import child_nodes, view_nodes
from PyQt5.QtCore import QUuid

from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QColor

log = logging.getLogger("krita_relay_bridge")


def parse_color(value, field: str) -> QColor:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value):
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be #RRGGBB or #RRGGBBAA")
    return QColor(*bytes.fromhex(value[1:]))


def require_abs_path(path, label: str = "path", *, suffix: str | None = None) -> str:
    if not isinstance(path, str) or "\x00" in path or not Path(path).is_absolute():
        raise OpError(protocol.INVALID_PARAMS, f"{label} must be an absolute file path")
    if suffix is not None and not path.endswith(suffix):
        raise OpError(protocol.INVALID_PARAMS, f"{label} must be a path ending in {suffix}")
    return path


def require_cache_output_path(ctx, path, subdir: str, *, label: str = "out_path", suffix: str | None = None) -> str:
    checked = require_abs_path(path, label, suffix=suffix)
    target = Path(checked)
    if target.is_symlink():
        raise OpError(protocol.INVALID_PARAMS, f"{label} must not be a symlink")
    if getattr(ctx, "confine_cache_paths", True):
        base = (protocol.cache_dir() / subdir).resolve(strict=False)
        if not target.resolve(strict=False).is_relative_to(base):
            raise OpError(protocol.INVALID_PARAMS, f"{label} must reside inside the private cache directory")
    return checked


def write_private_bytes(path: str, data: bytes | memoryview) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
        try:
            if sys.platform != "win32":
                os.fchmod(fd, 0o600)
        except Exception:
            os.close(fd)
            raise
        with os.fdopen(fd, "wb") as stream:
            if stream.write(data) != len(data):
                raise OSError("Incomplete pixel exchange write")
    except OSError as exc:
        raise OpError(protocol.INVALID_PARAMS, f"cannot write {path}: {exc}") from None


@contextlib.contextmanager
def scratch_document(app, width: int, height: int, name: str, model: str, depth: str, profile: str,
                     resolution: float = 72.0):
    scratch = app.createDocument(width, height, name, model, depth, profile, resolution)
    if scratch is None:
        raise OpError(protocol.OPERATION_FAILED, f"could not create scratch document {name!r}")
    try:
        yield scratch
    finally:
        with contextlib.suppress(Exception):
            scratch.setModified(False)
        scratch.close()


def node_uuid(node) -> str:
    return node.uniqueId().toString().strip("{}")


def _native_node(doc, wanted):
    # Look up canonical IDs inside the current document only. Qt accepts
    # spellings (e.g. uppercase) that the legacy search treats as names.
    if len(wanted) != 36:
        return None
    try:
        lookup = getattr(doc, "nodeByUniqueID", None)
        if callable(lookup):
            uid = QUuid(wanted)
            if not uid.isNull() and uid.toString().strip("{}") == wanted:
                node = lookup(uid)
                if node is not None and node_uuid(node) == wanted:
                    return node
    except (AttributeError, RuntimeError, TypeError, ValueError):
        # Older libkis versions can lack a usable QUuid binding.
        pass
    return None


def find_node(doc, layer):
    """Find a layer by UUID or unique name; defaults to the active layer when layer is None."""
    if layer is None:
        node = doc.activeNode()
        if node is None:
            raise OpError(protocol.NODE_NOT_FOUND, "the document has no active layer; pass layer")
        return node
    if not isinstance(layer, str) or not layer.strip("{}"):
        raise OpError(protocol.INVALID_PARAMS, "layer must be a layer uuid or name")
    wanted = layer.strip("{}")
    root = doc.rootNode()
    if node_uuid(root) == wanted:
        return root
    found = _native_node(doc, wanted)
    if found is not None:
        return found
    named, stack = [], list(child_nodes(root))
    while stack:
        node = stack.pop()
        if node_uuid(node) == wanted:
            return node
        if node.name() == layer:
            named.append(node)
        stack.extend(child_nodes(node))
    if len(named) == 1:
        return named[0]
    if named:
        raise OpError(protocol.INVALID_PARAMS,
                      f"{len(named)} layers are named {layer!r}; pass the uuid from "
                      "status --doc")
    raise OpError(protocol.NODE_NOT_FOUND,
                  f"no layer {layer!r} in this document; call status --doc for the layer tree")


def ancestors_unlocked(node) -> bool:
    while node is not None:
        if node.locked():
            return False
        node = node.parentNode()
    return True


def placement_target(doc, params):
    position, above, below = (params.get(key) for key in ("position", "above", "below"))
    if position not in (None, "top", "bottom") or sum(value is not None for value in (position, above, below)) > 1:
        raise OpError(protocol.INVALID_PARAMS, "pass at most one of position (top or bottom), above or below")
    if above is None and below is None:
        return position, None
    anchor = find_node(doc, above if above is not None else below)
    if anchor.parentNode() is None or anchor.type().endswith("mask"):
        raise OpError(protocol.INVALID_PARAMS, "above or below must identify a layer")
    return "above" if above is not None else "below", anchor


def resolve_placement(doc, params):
    position, anchor = placement_target(doc, params)
    parent = anchor.parentNode() if anchor is not None else doc.rootNode()
    if not ancestors_unlocked(parent):
        raise OpError(protocol.OPERATION_FAILED, "the destination or one of its ancestors is locked")
    siblings = child_nodes(parent)
    if position == "bottom" and siblings:
        return parent, siblings[0], True
    if position == "below":
        index = next(index for index, node in enumerate(siblings) if node_uuid(node) == node_uuid(anchor))
        return parent, siblings[max(0, index - 1)], index == 0
    return parent, anchor, False


def at_index(node, parent, index):
    actual_parent = node.parentNode()
    if actual_parent is None or node_uuid(actual_parent) != node_uuid(parent):
        return False
    children = child_nodes(parent)
    return 0 <= index < len(children) and node_uuid(children[index]) == node_uuid(node)


def selected_nodes(app, doc):
    from .undo import active_target_view

    view = active_target_view(app, doc)
    return view_nodes(view) if view is not None else []


def restore_active_node(doc, previous):
    if previous is not None and previous.parentNode() is not None:
        doc.setActiveNode(previous)


def _lower_to_bottom(ctx, doc_id, doc, node, parent, anchor, deadline, capacity_floor, *, before_trigger=None):
    from .undo import confirm_move

    app = ctx.app()
    action = app.action("move_layer_down")
    expanded = anchor.type() == "grouplayer" and not anchor.collapsed()
    try:
        if expanded:
            anchor.setCollapsed(True)
        doc.setActiveNode(node)
        ctx.process_events()
        selection = selected_nodes(app, doc)
        if [node_uuid(selected) for selected in selection] != [node_uuid(node)]:
            raise OpError(protocol.OPERATION_FAILED,
                          f"document {doc_id}: the target layer is not solely selected; 1 confirmed step")
        if action is None or not action.isEnabled():
            raise OpError(protocol.OPERATION_FAILED,
                          f"document {doc_id}: move_layer_down unavailable; 1 confirmed step")
        if not (at_index(anchor, parent, 0) and at_index(node, parent, 1)):
            raise OpError(protocol.OPERATION_FAILED,
                          f"document {doc_id}: layer position changed before move_layer_down; 1 confirmed step")

        def position_matches():
            return at_index(node, parent, 0) and at_index(anchor, parent, 1)

        command = confirm_move(ctx, doc_id, doc, action, deadline, position_matches, capacity_floor,
                               before_trigger=before_trigger)
        return {"document_id": doc_id, "undo_steps": 2, "undo_command": command,
                "width": doc.width(), "height": doc.height(), "uuid": node_uuid(node), "name": node.name()}
    finally:
        if expanded:
            anchor.setCollapsed(False)


def insert_node(ctx, doc_id, doc, placement, make_node, *, deadline_mono=None,
                restore_active=False, after_add=None, effect=None, expected_type="paintlayer", before_add=None, **extra):
    from .outcomes import WriteEffect, attachment_before, recheck_history, recheck_layer, verify_attachment
    from .undo import (check_deadline, document_in_front, move_baseline, move_deadline,
                       require_single_view, sync_active_view)

    parent, anchor, needs_lower = placement
    app = ctx.app()

    def _require_bottom_anchor():
        if not ancestors_unlocked(parent) or not at_index(anchor, parent, 0):
            raise OpError(protocol.OPERATION_FAILED,
                          f"document {doc_id}: bottom anchor changed before attachment; inspect the layer tree")

    def add():
        node = make_node(parent)
        if node is None:
            raise OpError(protocol.OPERATION_FAILED, "Krita could not create the layer")
        if before_add is not None:
            before_add()
        if needs_lower:
            _require_bottom_anchor()
        snapshot = attachment_before(ctx, doc, parent, node, anchor, expected_type)
        check_deadline(deadline_mono, doc_id, 0)
        effect.begin("attach_layer")
        accepted = parent.addChildNode(node, anchor)
        step = write_result(ctx, doc_id, doc, 1, uuid=snapshot.node_id, name=node.name(),
                            verify=lambda: verify_attachment(ctx, doc, effect, snapshot, accepted),
                            **extra)
        effect.phase = "initialize_layer"
        # Once attached, a fill layer still needs its generator even after expiry.
        if after_add is not None:
            after_add(node)
            # setActiveNode and initialization can synchronously dispatch edits.
            recheck_layer(ctx, doc, effect)
        effect.applied = not (needs_lower or effect.needs_mask)
        if after_add is not None:
            recheck_history(ctx, doc, effect)
        effect.phase = "finish_layer"
        check_deadline(deadline_mono, doc_id, effect.steps)
        return node, step

    with (WriteEffect(doc_id) if effect is None else contextlib.nullcontext(effect)) as effect:
        if not needs_lower:
            sync_active_view(app)
            return effect.success(add()[1])

        require_single_view(app, doc)
        deadline = move_deadline(deadline_mono)
        with document_in_front(app, doc, ctx.process_events, sync_current=True):
            _require_bottom_anchor()
            _, capacity_floor = move_baseline(ctx, doc_id, doc, deadline, 1, preceding_writes=1)
            selection = selected_nodes(app, doc)
            previous = selection[0] if len(selection) == 1 else doc.activeNode()
            try:
                node, _ = add()
                effect.phase = "lower_layer"
                result = _lower_to_bottom(ctx, doc_id, doc, node, parent, anchor, deadline, capacity_floor,
                                          before_trigger=lambda: effect.begin("lower_layer"))
                effect.pending = False
                effect.steps += 1
            finally:
                if restore_active:
                    restore_active_node(doc, previous)
        recheck_layer(ctx, doc, effect, lowered=True)
        effect.applied = True
        return effect.success({**result, **extra})


def write_result(ctx, doc_id: str, doc, steps: int, *, edited=True, verify=None, **extra) -> dict:
    """Wait for Krita completion and report undo step count, top command name, and canvas size."""
    from .outcomes import WriteResult
    from .undo import document_in_front, native_history, safe_fingerprint, top_command

    doc.waitForDone()
    # Undo commands are pushed on completion via queued signals; pump events before reading.
    ctx.process_events()
    app = ctx.app()
    result = {"document_id": doc_id, "undo_steps": steps}
    if not steps:
        result["undo_command"] = None
        answer = WriteResult({**result, "width": doc.width(), "height": doc.height(), **extra})
        answer.confirmed_undo_steps = 0
        answer.undo_steps_unknown = False
        return answer
    else:
        try:
            with document_in_front(app, doc, ctx.process_events, sync_on_switch=edited):
                result["undo_command"] = top_command(app)
                # Verified attachments read the live cursor after view restoration.
                # Avoid a duplicate traversal of the entire Qt widget tree here.
                if verify is None:
                    native = native_history(app, doc)
        except Exception as exc:
            native = None
            log.debug("top_command lookup failed for %s", doc_id, exc_info=True)
            result["undo_command"], result["undo_note"] = None, str(exc)
        # Restoring the previous view may pump more events and change the tree.
        if verify is not None:
            native = verify()
            if native is None:
                result["undo_command"] = None
                ctx.documents.history.for_document(doc_id).mark_unknown()
                return {**result, "width": doc.width(), "height": doc.height(), **extra}
            result["undo_command"] = native[1]
        fingerprint = safe_fingerprint(doc)
        for _ in range(steps):
            ctx.documents.history.record_write(doc_id, result["undo_command"], fingerprint)
        ctx.documents.history.for_document(doc_id).sync_cursor(native, written=True)
    return {**result, "width": doc.width(), "height": doc.height(), **extra}


def edit_without_selection(ctx, doc_id, doc, saved, updated, edit, **extra):
    history = ctx.documents.history.for_document(doc_id)
    restore = saved
    confirmed = False

    def record(**fields):
        next_token = history.next_token
        result = write_result(ctx, doc_id, doc, 1, **fields)
        if history.next_token == next_token:
            raise RuntimeError("could not confirm the undo entry")
        return result

    try:
        try:
            doc.setSelection(None)
            record()
            try:
                edit()
            except OpError:
                confirmed = True
                raise
            record()
            restore = updated
            confirmed = True
        finally:
            restored = False
            try:
                doc.setSelection(restore)
                result = record(**extra)
                restored = True
            finally:
                if not confirmed or not restored:
                    history.mark_unknown()
    except Exception as error:
        if confirmed and restored:
            raise
        raise OpError(protocol.OPERATION_FAILED,
                      f"document {doc_id}: {error}; edit outcome unknown, observe the fixed target before retrying") from error
    return {**result, "undo_steps": 3}
