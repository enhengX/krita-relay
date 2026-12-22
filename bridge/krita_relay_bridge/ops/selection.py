"""Read the canvas bounds and the exterior value of an existing selection."""


def canvas_rect(doc):
    bounds = doc.bounds()
    return bounds.x(), bounds.y(), bounds.width(), bounds.height()


def nonempty_selection(doc):
    selection = doc.selection()
    if selection is None or (selection.width() > 0 and selection.height() > 0):
        return selection
    # An inverted selection can cover the canvas even when its stored bounds are empty.
    return selection if selection_default_pixel(selection) else None


def selection_default_pixel(selection) -> int:
    raw = bytes(selection.pixelData(selection.x() - 1, selection.y() - 1, 1, 1))
    return raw[0] if len(raw) == 1 else 0
