"""Canvas resizing and aspect ratio crops in document pixels."""

ANCHORS = {
    "top_left": (0.0, 0.0), "top": (0.5, 0.0), "top_right": (1.0, 0.0),
    "left": (0.0, 0.5), "center": (0.5, 0.5), "right": (1.0, 0.5),
    "bottom_left": (0.0, 1.0), "bottom": (0.5, 1.0), "bottom_right": (1.0, 1.0),
}


def aspect_crop(width: int, height: int, ratio: float, anchor: str = "center"):
    """Largest rectangle with aspect ratio `ratio` inside the canvas, positioned by `anchor`."""
    if width / height > ratio:
        w, h = min(width, max(1, round(height * ratio))), height
    else:
        w, h = width, min(height, max(1, round(width / ratio)))
    fx, fy = ANCHORS[anchor]
    return round((width - w) * fx), round((height - h) * fy), w, h


def canvas_rect(width: int, height: int, new_width: int, new_height: int, anchor: str = "center"):
    """Parameters for resizeImage: new canvas rect in the old coordinate system. `anchor` pins the old image."""
    fx, fy = ANCHORS[anchor]
    return (-round((new_width - width) * fx), -round((new_height - height) * fy),
            new_width, new_height)
