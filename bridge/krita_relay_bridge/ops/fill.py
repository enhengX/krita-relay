"""Create a solid-color fill layer with an owned selection."""
from __future__ import annotations

from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QColor
from .common import insert_node, parse_color, resolve_placement
from .outcomes import WriteEffect
from .selection import canvas_rect, nonempty_selection


def ops(ctx):
    def create(params, *, deadline_mono=None):
        with WriteEffect(None) as effect:
            name, color = params.get("name"), params.get("color")
            use_selection = params.get("use_selection", False)
            if not isinstance(name, str) or not name.strip():
                raise OpError(protocol.INVALID_PARAMS, "name must be a non-empty string")
            qcolor = parse_color(color, "color")
            if not isinstance(use_selection, bool):
                raise OpError(protocol.INVALID_PARAMS, "use_selection must be true or false")
            alpha = qcolor.alpha()
            doc_id, doc = ctx.documents.resolve(params.get("document_id"))
            effect.document_id = doc_id
            placement = resolve_placement(doc, params)
            from krita import InfoObject, Selection
            if use_selection:
                current = nonempty_selection(doc)
                if current is None:
                    raise OpError(protocol.INVALID_PARAMS, "Select an area in Krita before using --use-selection")
                selection = current.duplicate()
            else:
                selection = Selection()
                selection.select(*canvas_rect(doc), 255)
            info = InfoObject()
            info.setProperty("color", QColor(qcolor.red(), qcolor.green(), qcolor.blue()))

            def make_node(parent):
                layer = doc.createFillLayer(name, "color", info, selection)
                if layer is None:
                    raise OpError(protocol.UNSUPPORTED_OPERATION, "this Krita has no color fill generator")
                layer.setOpacity(alpha)
                return layer

            def after_add(layer):
                effect.begin("set_generator")
                try:
                    accepted = layer.setGenerator("color", info)
                except Exception:
                    raise OpError(protocol.OPERATION_FAILED,
                                  "Fill layer added but generator outcome unknown") from None
                effect.pending = False
                if not accepted:
                    raise OpError(protocol.OPERATION_FAILED, "Fill layer added but generator rejected")
                doc.refreshProjection()
                doc.waitForDone()

            x, y, width, height = canvas_rect(doc)
            return insert_node(ctx, doc_id, doc, placement, make_node, deadline_mono=deadline_mono,
                               effect=effect, expected_type="filllayer", restore_active=True,
                               after_add=after_add, generator="color",
                               canvas_selection_rect={"x": x, "y": y, "width": width, "height": height})

    return {"fill.create": create}
