"""Session and read-only document ops: hello, status, doc.info."""
from __future__ import annotations

import os

from ..node_wrappers import app_documents, child_nodes
from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QT_API
from .common import node_uuid
from .undo import active_target_view, native_history

# V2 requires patch and mask digests. Advertising v1 would
# let an older CLI start a batch it cannot finish.
BRIDGE_FEATURES = (
    "source_guard_v1", "local_recolor_v2", "recolor_export_v1", "recolor_geometry_v1",
    "inline_sample_v1", "fast_png_v1", "modal_guard_v1", "host_capabilities_v1", "save_copy_v1",
)
_DOC_CAPABILITY_NAMES = (
    "history_dock", "document_export", "document_geometry",
    "document_masks", "node_pixels", "node_uuid_lookup",
)
_CAPABILITY_NOTE = "Method presence does not guarantee every runtime overload works."


def static_hello_info(plugin_version: str, krita_version: str) -> dict:
    return {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "plugin_version": plugin_version,
        "features": list(BRIDGE_FEATURES),
        "krita_version": krita_version,
        "qt_api": QT_API,
    }


def _first_paint_layer(root):
    if root is None:
        return None
    stack = list(child_nodes(root))
    while stack:
        node = stack.pop(0)
        if node.type() == "paintlayer":
            return node
        stack.extend(child_nodes(node))
    return None


def _has_actions(app, names) -> bool:
    try:
        return all(app.action(name) is not None for name in names)
    except Exception:
        return False


def _has_methods(obj, names) -> bool:
    return all(callable(getattr(obj, name, None)) for name in names)


def probe_host_capabilities(app, *, modal_open: bool = False) -> dict:
    """Read-only three-state capability probe; never mutates documents or history."""
    available, missing, unchecked = [], [], []

    get_window = getattr(app, "activeWindow", None)
    no_window = False
    if callable(get_window):
        try:
            no_window = get_window() is None
        except Exception:
            no_window = False

    action_checks = (
        ("undo_actions", ("edit_undo", "edit_redo")),
        ("mirror_actions", ("mirrorAllNodesX", "mirrorAllNodesY")),
        ("move_layer_down_action", ("move_layer_down",)),
    )
    if no_window:
        unchecked.extend({"name": cap_name, "reason": "no_active_window"} for cap_name, _ in action_checks)
    else:
        for cap_name, actions in action_checks:
            (available if _has_actions(app, actions) else missing).append(cap_name)

    if modal_open:
        unchecked.extend({"name": name, "reason": "modal_open"} for name in _DOC_CAPABILITY_NAMES)
        return {"available": available, "missing": missing, "unchecked": unchecked, "note": _CAPABILITY_NOTE}

    doc = app.activeDocument()
    if doc is None:
        docs = app_documents(app)
        doc = docs[0] if docs else None
    if doc is None:
        unchecked.extend({"name": name, "reason": "no_open_document"} for name in _DOC_CAPABILITY_NAMES)
        return {"available": available, "missing": missing, "unchecked": unchecked, "note": _CAPABILITY_NOTE}

    try:
        if active_target_view(app, doc) is None:
            unchecked.append({"name": "history_dock", "reason": "no_active_view"})
        else:
            (available if native_history(app, doc) is not None else missing).append("history_dock")
    except Exception:
        missing.append("history_dock")

    for cap_name, methods in (
        ("document_export", ("exportImage", "batchmode", "setBatchmode")),
        ("document_geometry", ("crop", "resizeImage", "scaleImage", "rotateImage", "refreshProjection", "waitForDone")),
        ("document_masks", ("createNode", "createTransparencyMask", "createFilterMask", "createFillLayer",
                            "selection", "setSelection")),
    ):
        (available if _has_methods(doc, methods) else missing).append(cap_name)

    try:
        root = doc.rootNode()
        node = _first_paint_layer(root) or root
    except Exception:
        node = None
    if node is None:
        unchecked.append({"name": "node_pixels", "reason": "no_layer"})
    else:
        (available if _has_methods(node, ("projectionPixelData", "pixelData", "setPixelData", "bounds"))
         else missing).append("node_pixels")

    (available if _has_methods(doc, ("nodeByUniqueID",)) else missing).append("node_uuid_lookup")
    return {"available": available, "missing": missing, "unchecked": unchecked, "note": _CAPABILITY_NOTE}


def _rect(r) -> dict:
    return {"x": r.x(), "y": r.y(), "width": r.width(), "height": r.height()}


def _node_tree(node) -> dict:
    return {
        "uuid": node_uuid(node), "name": node.name(), "type": node.type(),
        "visible": node.visible(), "opacity": node.opacity(),
        "blending_mode": node.blendingMode(), "locked": node.locked(),
        "bounds": _rect(node.bounds()),
        "children": [_node_tree(c) for c in child_nodes(node)],
    }


def _same(a, b) -> bool:
    return a is not None and b is not None and a == b


def ops(ctx) -> dict:
    def summary(doc_id, doc) -> dict:
        file_name = doc.fileName()
        name = doc.name() or os.path.basename(file_name)
        return {"document_id": doc_id, "name": name, "file_name": file_name,
                "width": doc.width(), "height": doc.height(),
                "active": _same(doc, ctx.app().activeDocument())}

    def hello(params):
        theirs = params.get("protocol_version")
        if theirs != protocol.PROTOCOL_VERSION:
            raise OpError(protocol.PROTOCOL_MISMATCH,
                          f"Krita plugin speaks protocol {protocol.PROTOCOL_VERSION}, "
                          f"CLI speaks {theirs}; install matching versions of "
                          "krita-relay and the Krita plugin")
        return static_hello_info(ctx.plugin_version, ctx.app().version())

    def doc_list(params):
        return {"documents": [summary(i, d) for i, d in ctx.documents.open_documents()]}

    def status(params):
        include_cap = params.get("include_capabilities", False)
        if not isinstance(include_cap, bool):
            raise OpError(protocol.INVALID_PARAMS, "include_capabilities must be a boolean")
        try:
            modal_open = ctx.active_modal() is not None
        except Exception:
            modal_open = False
        result = {**hello({"protocol_version": protocol.PROTOCOL_VERSION}), **doc_list(params),
                  "modal_open": modal_open}
        if include_cap:
            result["host_capabilities"] = probe_host_capabilities(ctx.app(), modal_open=modal_open)
        return result

    def doc_info(params):
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        summary_only = params.get("summary_only", False)
        if not isinstance(summary_only, bool):
            raise OpError(protocol.INVALID_PARAMS, "summary_only must be a boolean")
        if summary_only:
            return {"document_id": doc_id, "width": doc.width(), "height": doc.height()}
        selection, active = doc.selection(), doc.activeNode()
        return {
            **summary(doc_id, doc),
            "x_res": doc.xRes(), "y_res": doc.yRes(),
            "color_model": doc.colorModel(), "color_depth": doc.colorDepth(),
            "color_profile": doc.colorProfile(), "modified": doc.modified(),
            "active_layer": node_uuid(active) if active is not None else None,
            "selection": _rect(selection) if selection is not None else None,
            "layers": [_node_tree(n) for n in child_nodes(doc.rootNode())],
        }

    return {"hello": hello, "status": status, "doc.info": doc_info}
