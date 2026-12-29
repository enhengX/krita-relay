"""Minimal libkis test doubles implementing only what bridge ops call."""
import itertools
import math
import struct

from PyQt5.QtCore import QAbstractListModel, QStringListModel
from PyQt5.QtWidgets import QListView

from krita_relay_bridge.documents import DocumentRegistry
from krita_relay_bridge.ops import OpContext, build_ops
from krita_relay_bridge.ops.common import write_result
from krita_relay_bridge.qt_compat import QByteArray, QImage
from krita_relay_bridge.version import PLUGIN_VERSION

SRGB = ("RGBA", "U8", "sRGB-elle-V2-srgbtrc.icc")
_uuids = itertools.count(0x100)


def new_uuid():
    return f"00000000-0000-0000-0000-{next(_uuids):012x}"


class FakeRect:
    def __init__(self, x, y, w, h):
        self._v = (x, y, w, h)

    def x(self):
        return self._v[0]

    def y(self):
        return self._v[1]

    def width(self):
        return self._v[2]

    def height(self):
        return self._v[3]


class FakeUuid:
    def __init__(self, value):
        self._value = value

    def toString(self):
        return "{" + self._value + "}"


class FakeNode:
    def __init__(self, name, node_type="paintlayer", uuid="00000000-0000-0000-0000-000000000001",
                 children=(), bounds=(0, 0, 10, 10), locked=False, color=SRGB, pixels=b""):
        self._name, self._type, self._uuid = name, node_type, uuid
        self._children, self._bounds = list(children), bounds
        self._locked, self._color = locked, color
        self._opacity, self._visible, self._blending = 255, True, "normal"
        self._inherit_alpha = False
        self._parent, self._doc = None, None
        for child in self._children:
            child._parent = self
        self.pixels = pixels              # contents returned by pixelData / written by setPixelData
        self.projection_reads = 0         # number of projectionPixelData calls
        self.written_in_tree = None       # whether node was in the layer tree during setPixelData
        self.source = None
        self._collapsed = False
        if node_type == "filtermask":
            self._blending = "copy"

    def name(self):
        return self._name

    def type(self):
        return self._type

    def uniqueId(self):
        return FakeUuid(self._uuid)

    def visible(self):
        return self._visible

    def opacity(self):
        return self._opacity

    def blendingMode(self):
        return self._blending

    def inheritAlpha(self):
        return self._inherit_alpha

    def locked(self):
        return self._locked

    def collapsed(self):
        return self._collapsed

    def setCollapsed(self, value):
        self._collapsed = value

    def bounds(self):
        return FakeRect(*self._bounds)

    def childNodes(self):
        return list(self._children)

    def parentNode(self):
        return self._parent

    def colorModel(self):
        return self._color[0]

    def colorDepth(self):
        return self._color[1]

    def colorProfile(self):
        return self._color[2]

    def setVisible(self, value):
        self._visible = value

    def setOpacity(self, value):
        self._opacity = value

    def setSelection(self, selection):
        self.source = selection

    def selection(self):
        return self.source

    def setBlendingMode(self, value):
        self._blending = value
        if self._doc is not None:
            self._doc.did("Blending Mode", "setBlendingMode", value)

    def remove(self):
        if self._parent is None:
            return False
        self._parent._children.remove(self)
        self._parent = None
        if self._doc is not None:
            self._doc.did("Remove Layer", "remove", self.name())
        return True

    def pixelData(self, x, y, w, h):
        if self.type() == "transparencymask" and self.source is not None:
            return self.source.pixelData(x, y, w, h)
        if self.type() == "filtermask" and isinstance(self.source, FakeSelection):
            return self.source.pixelData(x, y, w, h)
        if self.type() == "filtermask" and self.source is not None:
            return QByteArray(b"\xff" * (w * h))
        return self._read_pixels(x, y, w, h)

    def projectionPixelData(self, x, y, w, h):
        self.projection_reads += 1
        return self._read_pixels(x, y, w, h)

    def _read_pixels(self, x, y, w, h):
        bx, by, bw, bh = self._bounds
        bpp = 4 * {"U8": 1, "U16": 2, "F16": 2, "F32": 4}.get(self._color[1], 1)
        if (bw <= 0 or bh <= 0) and self.pixels == b"":
            return QByteArray(bytes(w * h * bpp))
        if len(self.pixels) == bw * bh * bpp and (x, y, w, h) != self._bounds and bw > 0 and bh > 0:
            left, top = max(bx, x), max(by, y)
            right, bottom = min(bx + bw, x + w), min(by + bh, y + h)
            out = bytearray(w * h * bpp)
            if left < right and top < bottom:
                span = (right - left) * bpp
                for row in range(top, bottom):
                    src = ((row - by) * bw + (left - bx)) * bpp
                    dst = ((row - y) * w + (left - x)) * bpp
                    out[dst:dst + span] = self.pixels[src:src + span]
            return QByteArray(bytes(out))
        return self.pixels

    def setPixelData(self, data, x, y, w, h):
        self.written_in_tree = self._parent is not None
        self.pixels, self._bounds = bytes(data), (x, y, w, h)
        return True

    def addChildNode(self, child, above):
        index = self._children.index(above) + 1 if above is not None else len(self._children)
        self._children.insert(index, child)
        child._parent = self
        _adopt(child, self._doc)
        if self._doc is not None:
            self._doc.did("Add Layer", "addChildNode", child.name())
        return True


def _adopt(node, doc):
    node._doc = doc
    for child in node._children:
        _adopt(child, doc)


class FakeSelection(FakeRect):
    def __init__(self, x=0, y=0, w=0, h=0, *, default_pixel=0):
        super().__init__(x, y, w, h)
        self.default_pixel = default_pixel
        self.calls = []
        self.pixel_reads = []
        self.mask = None

    def pixelData(self, x, y, width, height):
        self.pixel_reads.append((x, y, width, height))
        left, top, mask_width, mask_height = self._v
        data = bytes(
            (self.mask[(row - top) * mask_width + col - left] if self.mask is not None else 255)
            if left <= col < left + mask_width and top <= row < top + mask_height
            else self.default_pixel
            for row in range(y, y + height) for col in range(x, x + width)
        )
        return QByteArray(data)

    def duplicate(self):
        copy = type(self)(*self._v, default_pixel=self.default_pixel)
        copy.mask = self.mask
        return copy

    def setPixelData(self, data, x, y, width, height):
        self.calls.append("setPixelData")
        self._v = (x, y, width, height)
        self.mask = bytes(data)

    def invert(self):
        self.calls.append("invert")
        self.default_pixel = 255 - self.default_pixel
        if self.width() and self.height():
            self.mask = bytes(255 - value for value in bytes(self.pixelData(*self._v)))


class FakeDocument:
    def __init__(self, name="a.png", width=40, height=20, layers=(), selection=None,
                 active_node=None, color=SRGB, stack=None):
        self._name, self._w, self._h = name, width, height
        self._root = FakeNode("root", "grouplayer", uuid="root", children=layers, bounds=(0, 0, width, height), color=color)
        self._selection, self._active_node = selection, active_node
        self._color, self.stack = color, stack
        self._frame = 0
        self.render_calls = []
        self.calls = []  # recorded write ops, e.g. ("crop", 0, 0, 10, 10)
        self.wait_calls = 0
        self.refresh_calls = 0
        self.mask_selection_overload = True  # False simulates older libkis without Selection overload
        self.closed = False
        self.color_space_calls = []
        self._file_name, self._modified = "/images/" + name, False
        self._batch = False
        self.fill_generator_available = True
        _adopt(self._root, self)

    def did(self, command, *call):
        """Record a write op; pushes an undo command when the fake undo stack is installed."""
        self.calls.append(call)
        if self.stack is not None:
            self.stack.push(command)
        elif hasattr(self, "native_history"):
            self.native_history.change(self, command, self._selection)

    def name(self):
        return self._name

    def fileName(self):
        return self._file_name

    def setFileName(self, name):
        self._file_name = name

    def setModified(self, value):
        self._modified = value

    def currentTime(self):
        return self._frame

    def width(self):
        return self._w

    def height(self):
        return self._h

    def bounds(self):
        return FakeRect(0, 0, self._w, self._h)

    def xRes(self):
        return 72.0

    def yRes(self):
        return 72.0

    def colorModel(self):
        return self._color[0]

    def colorDepth(self):
        return self._color[1]

    def colorProfile(self):
        return self._color[2]

    def setColorSpace(self, model, depth, profile):
        if model != "RGBA" or depth not in ("U8", "U16", "F16", "F32") or not profile:
            return False
        src_model, src_depth, _ = self._color
        linearize = "g10" in profile.lower()
        target = (model, depth, profile)

        def to_linear(u8_val):
            c = u8_val / 255.0
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        def convert_pixels(raw):
            if not raw or src_model != "RGBA":
                return raw
            if src_depth in ("U16", "F32") and depth == src_depth:
                # Gray samples measured in Krita 5.3.2.1 using the elle g10 and srgbtrc profiles.
                code, encoded, linear = {
                    "U16": ("<4H", 32896, 14146),
                    "F32": ("<4f", 0.501960813999176, 0.21585412323474884),
                }[depth]
                source, dest = (encoded, linear) if linearize else (linear, encoded)
                result = bytearray()
                for r, g, b, a in struct.iter_unpack(code, raw):
                    assert (r, g, b) == (source,) * 3
                    result.extend(struct.pack(code, dest, dest, dest, a))
                return bytes(result)
            if src_depth != "U8":
                return raw
            out = bytearray()
            for i in range(0, len(raw), 4):
                b, g, r, a = raw[i:i + 4]
                if depth == "U8":
                    out.extend((b, g, r, a))
                elif depth == "U16":
                    if linearize:
                        vals = (round(to_linear(b) * 65535), round(to_linear(g) * 65535),
                                round(to_linear(r) * 65535), a * 257)
                    else:
                        vals = (b * 257, g * 257, r * 257, a * 257)
                    out.extend(struct.pack("<4H", *vals))
                else:
                    fmt = "<4e" if depth == "F16" else "<4f"
                    rgb = (to_linear(r), to_linear(g), to_linear(b)) if linearize else (r / 255.0, g / 255.0, b / 255.0)
                    out.extend(struct.pack(fmt, *rgb, a / 255.0))
            return bytes(out)

        def walk(node):
            node._color = target
            if node.pixels:
                node.pixels = convert_pixels(node.pixels)
            for child in node.childNodes():
                walk(child)

        walk(self._root)
        self._color = target
        self.color_space_calls.append(target)
        return True

    def modified(self):
        return self._modified

    def selection(self):
        return self._selection

    def setSelection(self, selection):
        self._selection = selection
        self.did("", "setSelection", selection)  # Unnamed command in native Krita

    def activeNode(self):
        return self._active_node

    def setActiveNode(self, node):
        self._active_node = node

    def rootNode(self):
        return self._root

    def waitForDone(self):
        self.wait_calls += 1

    def close(self):
        self.closed = True
        return True

    def refreshProjection(self):
        self.refresh_calls += 1

    def thumbnail(self, w, h):
        self.render_calls.append(("thumbnail", w, h))
        return _solid_image(w, h)

    def projection(self, x, y, w, h):
        self.render_calls.append(("projection", x, y, w, h))
        return _solid_image(w, h)

    def crop(self, x, y, w, h):
        self._w, self._h = w, h
        self.did("Crop Image", "crop", x, y, w, h)

    def resizeImage(self, x, y, w, h):
        self._w, self._h = w, h
        self.did("Resize Image", "resizeImage", x, y, w, h)

    def scaleImage(self, w, h, xres, yres, strategy):
        self._w, self._h = w, h
        self.did("Scale Image", "scaleImage", w, h, xres, yres, strategy)

    def rotateImage(self, radians):
        c, s = abs(math.cos(radians)), abs(math.sin(radians))
        self._w, self._h = round(self._w * c + self._h * s), round(self._w * s + self._h * c)
        self.did("Rotate Image", "rotateImage", radians)

    def createNode(self, name, node_type):
        node = FakeNode(name, node_type, uuid=new_uuid(), bounds=(0, 0, 0, 0), color=self._color)
        node._doc = self
        if node_type == "paintlayer":
            node.layerStyleToAsl = lambda: ""
        return node

    def createTransparencyMask(self, name):
        return self.createNode(name, "transparencymask")

    def createFilterMask(self, name, filter_, source):
        if isinstance(source, FakeSelection) and not self.mask_selection_overload:
            raise TypeError("createFilterMask(): argument 3 has unexpected type 'Selection'")
        mask = self.createNode(name, "filtermask")
        mask_filter = FakeFilter(filter_.name())
        for key, value in sorted(filter_.configuration().props.items()):
            mask_filter.configuration().setProperty(key, value)
        mask.filter, mask.source = lambda: mask_filter, source
        if isinstance(source, FakeSelection):
            if source.default_pixel > 0:
                if source.width() > 0 and source.height() > 0:
                    sx, sy, sw, sh = source._v
                    left, top = min(sx, 0), min(sy, 0)
                    right, bottom = max(sx + sw, self._w), max(sy + sh, self._h)
                    mask._bounds = (left, top, right - left, bottom - top)
                else:
                    mask._bounds = (0, 0, self._w, self._h)
            else:
                mask._bounds = source._v
        else:
            mask._bounds = (0, 0, self._w, self._h)
        return mask


def _solid_image(w, h):
    image = QImage(w, h, QImage.Format_ARGB32)
    image.fill(0xFF336699)
    return image


def write_valid_image(path, width, height, *, color=0xFF112233) -> bytes:
    """Write a minimal valid PNG or JPEG matching the document dimensions."""
    from pathlib import Path

    target = Path(path)
    fmt = "JPEG" if target.suffix.lower() in (".jpg", ".jpeg") else "PNG"
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(color)
    assert image.save(str(target), fmt)
    return target.read_bytes()


class FakeAction:
    def __init__(self, enabled, text, trigger):
        self._enabled, self._text, self._trigger = enabled, text, trigger

    def isEnabled(self):
        return self._enabled()

    def text(self):
        return self._text()

    def trigger(self):
        self._trigger()


class FakeUndoStack:
    """Fake edit_undo / edit_redo: isEnabled is always True, empty stack text is "Undo " (no command)."""

    def __init__(self, done=(), undo_fmt="Undo %1", redo_fmt="Redo %1", deferred=False, limit=0):
        self.done, self.undone = list(done), []
        self.deferred, self.pending = deferred, []  # deferred: new commands become visible after flush (processEvents)
        self.undo_fmt, self.redo_fmt = undo_fmt, redo_fmt
        self.limit = limit

    def push(self, command):
        (self.pending if self.deferred else self.done).append(command)
        self.undone.clear()
        self._trim()

    def flush(self):
        """Simulate the event loop delivering queued undoTextChanged signals."""
        self.done.extend(self.pending)
        self.pending.clear()
        self._trim()

    def _trim(self):
        if self.limit:
            del self.done[:max(0, len(self.done) - self.limit)]

    def install(self, app):
        app.templates = {"Undo %1": self.undo_fmt, "Redo %1": self.redo_fmt}
        app.actions["edit_undo"] = FakeAction(
            lambda: True,
            lambda: self.undo_fmt.replace("%1", self.done[-1] if self.done else ""),
            lambda: self.done and self.undone.append(self.done.pop()))
        app.actions["edit_redo"] = FakeAction(
            lambda: True,
            lambda: self.redo_fmt.replace("%1", self.undone[-1] if self.undone else ""),
            lambda: self.undone and self.done.append(self.undone.pop()))
        app.actions["move_layer_down"] = FakeAction(
            lambda: True, lambda: "Lower Nodes", lambda: self.move(app, -1, "Lower Nodes"))

    def move(self, app, offset, command):
        doc = app.activeDocument()
        node, = app.windows()[0].activeView().selectedNodes()
        siblings = node.parentNode()._children
        index = siblings.index(node)
        adjacent = siblings[index + offset]
        assert adjacent.type() != "grouplayer" or adjacent.collapsed()
        siblings.pop(index)
        siblings.insert(index + offset, node)
        doc.did(command, "move", node.name(), index + offset)


class FakeView:
    def __init__(self, document):
        self._document = document

    def document(self):
        return self._document

    def selectedNodes(self):
        node = self._document.activeNode()
        return [node] if node is not None else []


class FakeUndoView:
    def __init__(self, done, undone):
        self.done = done
        self.undone = undone

    def inherits(self, name):
        return name == "KisUndoView"

    def model(self):
        return QStringListModel(["<empty>", *self.done, *reversed(self.undone)])

    def currentIndex(self):
        self._current_model = self.model()
        return self._current_model.index(len(self.done), 0)


class FakeWindow:
    def __init__(self, views=()):
        self._views = list(views)
        self._active = self._views[0] if self._views else None
        self.shown = []

    def activeView(self):
        return self._active

    def qwindow(self):
        return self

    def findChildren(self, model_type):
        if model_type != QListView or self._active is None:
            return []
        doc = self._active.document()
        if hasattr(self, "histories"):
            done, undone = self.histories[doc]
            return [FakeUndoView([item[0] for item in done], [item[0] for item in undone])]
        return [FakeUndoView(doc.stack.done, doc.stack.undone)] if doc.stack is not None else []

    def showView(self, view):
        self.shown.append(view)
        self._active = view

    def addView(self, document):
        view = FakeView(document)
        self._views.append(view)
        self._active = view
        return view

    def views(self):
        # In Krita, closing a document removes its views; simulate with the closed flag
        return [v for v in self._views if not getattr(v.document(), "closed", False)]


class KisNodeModel(QAbstractListModel):
    def __init__(self, window, trace):
        super().__init__()
        self.window, self.trace = window, trace

    def setData(self, index, value, role):
        assert not index.isValid() and value is False and role == 0x0101
        doc = self.window.activeView().document()
        self.trace.append(("clear", doc, index, value, role))
        doc._active_node = None
        return True


class FakeLayerWindow(FakeWindow):
    def __init__(self, views, trace):
        super().__init__(views)
        self.model = KisNodeModel(self, trace)

    def qwindow(self):
        return self

    def focusWidget(self):
        return None

    def centralWidget(self):
        return None

    def findChildren(self, model_type):
        return [self.model] if isinstance(self.model, model_type) else super().findChildren(model_type)


class FakeInfoObject:
    def __init__(self):
        self.props = {}
        self.calls = []

    def setProperty(self, key, value):
        self.calls.append((key, value))
        self.props[key] = value

    def properties(self):
        return dict(self.props)

    def property(self, key):
        return self.props.get(key)


class FakeFilter:
    def __init__(self, name):
        self._name = name
        self._info = FakeInfoObject()

    def name(self):
        return self._name

    @property
    def config(self):
        return dict(self._info.props)

    def configuration(self):
        return self._info


class FakeApp:
    FILTERS = ("hsvadjustment",)

    def __init__(self, documents=(), active=None, windows=()):
        self.docs, self.active = list(documents), active
        self._windows = list(windows)
        self.actions = {}
        self.templates = {}  # English template -> localized template
        self.filter_ids = list(self.FILTERS)
        self.created_documents = []

    def documents(self):
        return [doc for doc in self.docs if not doc.closed]

    def activeDocument(self):
        # Match Krita: determined by the first window's active view; fall back to active if no view
        if self._windows and self._windows[0].activeView() is not None:
            return self._windows[0].activeView().document()
        return self.active

    def version(self):
        return "5.3.2"

    def krita_i18n(self, text):
        return self.templates.get(text, text)

    def windows(self):
        return list(self._windows)

    def action(self, name):
        return self.actions.get(name)

    def readSetting(self, group, name, default):
        stack = self.activeDocument().stack
        return str(stack.limit) if name == "undoStackLimit" and stack is not None else default

    def filters(self):
        return list(self.filter_ids)

    def filter(self, name):
        return FakeFilter(name)

    def filterStrategies(self):
        return ["Bicubic", "Bilinear", "Box", "Lanczos3", "NearestNeighbor"]

    def createDocument(self, width, height, name, model, depth, profile, resolution):
        doc = FakeDocument(name=name, width=width, height=height, color=(model, depth, profile))
        self.docs.append(doc)
        self.created_documents.append(doc)
        return doc


class Selection(FakeSelection):
    def select(self, x, y, w, h, opacity):
        self._v = (x, y, w, h)


class NativeHistory:
    """Native action substitute that restores the document's selection per step."""

    def __init__(self, app):
        self.app = app
        self.histories = {doc: ([], []) for doc in app.docs}
        for doc in app.docs:
            doc.native_history = self
        for window in app.windows():
            window.histories = self.histories
        for direction in ("undo", "redo"):
            app.actions[f"edit_{direction}"] = FakeAction(
                lambda: True, lambda d=direction: self.text(d),
                lambda d=direction: self.trigger(d))

    def change(self, doc, command, selection):
        done, undone = self.histories[doc]
        done.append((command, doc._selection, selection))
        undone.clear()
        doc._selection = selection

    def text(self, direction):
        done, undone = self.histories[self.app.activeDocument()]
        source = done if direction == "undo" else undone
        return ("Undo " if direction == "undo" else "Redo ") + (source[-1][0] if source else "")

    def trigger(self, direction):
        doc = self.app.activeDocument()
        done, undone = self.histories[doc]
        source, target = (done, undone) if direction == "undo" else (undone, done)
        if source:
            item = source.pop()
            doc._selection = item[1] if direction == "undo" else item[2]
            target.append(item)


def confirmed(native, ctx, doc, doc_id, command, selection):
    native.change(doc, command, selection)
    return write_result(ctx, doc_id, doc, 1)


def make_context(app, process_events=None, *, confine_cache_paths=False):
    return OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                     plugin_version=PLUGIN_VERSION,
                     process_events=process_events or (lambda: None),
                     undo_capacity=lambda doc: (doc.stack.limit or float("inf")) if doc.stack else 0,
                     confine_cache_paths=confine_cache_paths)


def make_ops(app, process_events=None, *, confine_cache_paths=False):
    return build_ops(make_context(app, process_events, confine_cache_paths=confine_cache_paths))


def single_document(doc, stack=None):
    """One window, one view, one active document, with the fake undo stack installed."""
    stack = stack or FakeUndoStack()
    doc.stack = stack
    app = FakeApp([doc], active=doc, windows=[FakeWindow([FakeView(doc)])])
    stack.install(app)
    return app
