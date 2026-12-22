"""Create a monochrome filter mask on an RGBA paint layer."""
from __future__ import annotations

from .. import protocol
from ..dispatch import OpError
from .common import ancestors_unlocked, find_node, node_uuid, write_result
from .undo import sync_active_view


def _configure_monochrome(flt):
    # Keep Krita's own configuration object alive. Replacing it via setConfiguration
    # transfers ownership to the filter and can leave a dangling SIP pointer.
    config = flt.configuration()
    for key, value in (("h", 0), ("s", -100), ("v", 0), ("type", 1),
                       ("colorize", False), ("compatibilityMode", False)):
        config.setProperty(key, value)


def _paint_layer(doc, params):
    node = find_node(doc, params.get("layer"))
    if node.type() != "paintlayer":
        raise OpError(protocol.UNSUPPORTED_OPERATION,
                      f"layer {node.name()!r} is a {node.type()}; filters work on paint layers")
    if doc.colorModel() != "RGBA" or node.colorModel() != "RGBA":
        raise OpError(protocol.UNSUPPORTED_OPERATION, "filters require an RGBA document and target layer")
    if not ancestors_unlocked(node):
        raise OpError(protocol.OPERATION_FAILED, "the filter target or one of its ancestors is locked")
    return node


def _global_selection(doc):
    selection = doc.selection()
    return selection if selection is not None and selection.width() > 0 and selection.height() > 0 else None


def ops(ctx) -> dict:
    def create_mask(params):
        if params.keys() - {"document_id", "layer", "name", "use_selection"}:
            raise OpError(protocol.INVALID_PARAMS, "unknown monochrome mask parameter")
        use_selection = params.get("use_selection", True)
        if not isinstance(use_selection, bool):
            raise OpError(protocol.INVALID_PARAMS, "use_selection must be true or false")
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise OpError(protocol.INVALID_PARAMS, "name must be a non-empty string")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        node = _paint_layer(doc, params)
        if use_selection and any(child.type() == "selectionmask" for child in node.childNodes()):
            raise OpError(protocol.UNSUPPORTED_OPERATION,
                          "filter masks cannot copy a target-layer local selection; inspect the target")
        app = ctx.app()
        flt = app.filter("hsvadjustment") if "hsvadjustment" in app.filters() else None
        if flt is None:
            raise OpError(protocol.UNSUPPORTED_OPERATION, "this Krita has no hsvadjustment filter")
        _configure_monochrome(flt)
        selection = _global_selection(doc) if use_selection else None
        # FilterMask takes ownership. Keep the document's global selection intact.
        mask_source = selection.duplicate() if selection is not None else node
        sync_active_view(app)
        try:
            mask = doc.createFilterMask(name, flt, mask_source)
        except TypeError:  # older libkis only has the layer-bounds overload
            raise OpError(protocol.UNSUPPORTED_OPERATION,
                          "this Krita cannot create a filter mask with the requested selection") from None
        if mask is not None:
            _configure_monochrome(mask.filter())
        if mask is None or not node.addChildNode(mask, None):
            raise OpError(protocol.OPERATION_FAILED,
                          f"could not add a filter mask to {node.name()!r}")
        return write_result(ctx, doc_id, doc, 1, layer=node_uuid(node), uuid=node_uuid(mask), name=name)

    return {"filter.create_mask": create_mask}
