"""Session and read-only document ops: hello, status, doc.info."""
from __future__ import annotations

import os

from ..node_wrappers import child_nodes
from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QT_API
from .common import node_uuid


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
        return {"protocol_version": protocol.PROTOCOL_VERSION,
                "plugin_version": ctx.plugin_version,
                # V2 requires patch and mask digests. Advertising v1 would
                # let an older CLI start a batch it cannot finish.
                "features": ["source_guard_v1", "local_recolor_v2", "recolor_export_v1", "recolor_geometry_v1",
                             "inline_sample_v1", "fast_png_v1"],
                "krita_version": ctx.app().version(), "qt_api": QT_API}

    def doc_list(params):
        return {"documents": [summary(i, d) for i, d in ctx.documents.open_documents()]}

    def status(params):
        return {**hello({"protocol_version": protocol.PROTOCOL_VERSION}), **doc_list(params)}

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
