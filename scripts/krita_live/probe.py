"""Disposable Krita 5 plugin. Only controls documents created in this test session."""
import hashlib
import json
import os
from pathlib import Path
import time
import traceback

from krita import Krita, Selection
from PyQt5.QtCore import QByteArray, QStandardPaths, Qt, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QApplication

RUN = Path(os.environ["KR4_RUN"]).resolve()
KRA = RUN / "layers.kra"
APP = Krita.instance()
doc = source = None
seq = 0
last_request = time.monotonic()


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def uid(node):
    return node.uniqueId().toString().strip("{}")


def documents():
    from krita_relay_bridge.node_wrappers import app_documents

    return app_documents(APP)


def safe():
    check(doc is not None and APP.activeDocument() == doc and documents() == [doc],
          "Unexpected or inactive document")
    check(not doc.fileName() or Path(doc.fileName()).resolve() == KRA, "Unexpected document path")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(**data):
    # A new name per message avoids replacing a file held open by Windows.
    p = RUN / f"reply-{seq}.tmp"
    p.write_text(json.dumps(dict(data, pid=os.getpid(), seq=seq)), encoding="utf8")
    p.replace(p.with_suffix(".json"))


def defer(fn, ms=25):
    def call():
        try:
            fn()
        except Exception:
            write(error=traceback.format_exc())
            if not (RUN / "finish").exists():
                defer(poll)
    QTimer.singleShot(ms, call)


def close():
    global doc, source
    safe()
    doc.setModified(False)
    doc.close()
    doc = source = None


def shutdown():
    if doc is not None:
        close()
        return defer(shutdown, 350)
    if not documents() and not APP.activeDocument():
        APP.activeWindow().qwindow().close()


def children(parent):
    # The test probe must release the same temporary wrappers as the Bridge.
    from krita_relay_bridge.node_wrappers import child_nodes

    return child_nodes(parent)


def walk(parent):
    for item in children(parent):
        yield item
        yield from walk(item)


def snapshot():
    safe()
    doc.waitForDone()
    area = (0, 0, doc.width(), doc.height())
    tree = list(walk(doc.rootNode()))
    paints = [n for n in tree if n.type() == "paintlayer"]
    patch = next((n for n in paints if n.name() == "QA result"), None)
    sel = doc.selection()
    masks = [n for n in children(source) if n.type() == "transparencymask"]
    data = dict(source=uid(source), active=uid(doc.activeNode()), layers=len(paints), masks=len(masks),
                groups=sum(n.type() == "grouplayer" for n in tree),
                filters=sum(n.type() == "filtermask" for n in tree),
                source_sha=digest(source.pixelData(*area)), composite_sha=digest(doc.pixelData(*area)),
                patch_sha=digest(patch.pixelData(*area)) if patch else None,
                selection_sha=digest(sel.pixelData(*area)) if sel else None,
                size=[doc.width(), doc.height()], depth=doc.colorDepth())
    if doc.fileName() and not patch:
        # The reopened KRA has a U8 paint layer with no effects. Read the
        # underlying device independently of the Bridge's projection path.
        data["samples"] = []
        for i in range(16):
            x, y = 37 + i * 50, 40 + i * 43
            b, g, r, a = bytes(source.pixelData(x, y, 1, 1))
            data["samples"].append(dict(x=x, y=y, rgba=[r, g, b, a]))
    write(**data)
    defer(poll)


def artwork(name, size):
    # Only read the staged fixture, never a path supplied in a control packet.
    path = RUN / (name + (".jpg" if name in ("photo", "impasto") else ".png"))
    image = QImage(str(path))
    check(not image.isNull(), "Could not load the test fixture")
    aspect = Qt.KeepAspectRatio if name == "portrait" else Qt.KeepAspectRatioByExpanding
    image = image.scaled(size, size, aspect, Qt.SmoothTransformation).convertToFormat(QImage.Format_ARGB32)
    if name != "portrait":
        image = image.copy((image.width() - size) // 2, (image.height() - size) // 2, size, size)
    return image


def set_art(node, name, size):
    img = artwork(name, size)
    data = QByteArray(img.constBits().asstring(img.byteCount()))
    check(node.setPixelData(data, (size - img.width()) // 2, 0, img.width(), img.height()), "Cannot paint fixture")


def paint(node, pixel, size, x=0, y=0):
    check(node.setPixelData(QByteArray(pixel * (size * size)), x, y, size, size), "Cannot set native pixels")


def attach(parent, node):
    check(parent.addChildNode(node, None), "Could not attach fixture node")
    return node


def layered(size):
    """Save an actual 64-paint-layer KRA, then reopen it for the CLI checks."""
    for group in range(7):
        folder = attach(doc.rootNode(), doc.createGroupLayer(f"Details {group}"))
        for j in range(9):
            i = group * 9 + j
            node = doc.createNode(f"Swatch {i}", "paintlayer")
            edge = size // 32
            paint(node, bytes((i * 4, 120, 222, 176)), edge, (i % 8) * 3 * edge, (i // 8) * 3 * edge)
            attach(folder, node)
    doc.setActiveNode(source)
    doc.refreshProjection()
    doc.waitForDone()
    check(not KRA.exists(), "Existing project")
    doc.setBatchmode(True)
    check(doc.saveAs(str(KRA)), "Saving the test project failed")
    doc.waitForDone()
    close()
    defer(reopen, 400)


def reopen():
    global doc, source
    check(not documents(), "Unexpected open document")
    doc = APP.openDocument(str(KRA))
    check(doc is not None, "Cannot reopen the test project")
    APP.activeWindow().addView(doc)
    source, = [n for n in walk(doc.rootNode()) if n.name() == "Source"]
    defer(settle, 300)


def settle():
    safe()
    doc.setActiveNode(source)
    doc.refreshProjection()
    doc.waitForDone()
    defer(snapshot, 250)


def prepare(case):
    global source
    safe()
    size = doc.width()
    source, = children(doc.rootNode())
    source.setName("Source")
    if case in ("anime", "impasto", "photo", "portrait", "large", "layers"):
        set_art(source, "anime" if case in ("layers", "large") else case, size)
        if case == "layers":
            return layered(size)
    else:
        if case == "stress":
            source.setName("Backdrop")
            set_art(source, "anime", size)
            source = attach(doc.rootNode(), doc.createNode("Source", "paintlayer"))
        alpha = 128 if case in ("stress", "soft", "complex") else 255
        color = (255, 195, 49, 255) if case == "narrow" else (0, 0, 255, alpha)
        paint(source, bytes(color), size)
        if case == "complex":
            group = attach(doc.rootNode(), doc.createGroupLayer("Filter group"))
            detail = doc.createNode("Overlay", "paintlayer")
            paint(detail, bytes((250, 224, 0, 220)), size // 8)
            attach(group, detail)
            flt = APP.filter("hsvadjustment")
            check(flt is not None, "Missing hsvadjustment filter")
            attach(detail, doc.createFilterMask("Filter", flt, detail))
            weights = Selection()
            weights.select(0, 0, size // 4, size // 4, 255)
            weights.invert()
            mask = doc.createTransparencyMask("Existing mask")
            mask.setSelection(weights)
            attach(source, mask)
        if case in ("soft", "complex"):
            selection = Selection()
            row = bytes((255, 0, 128, 64)) * (size // 4)
            selection.setPixelData(QByteArray(row * size), 0, 0, size, size)
            doc.setSelection(selection)
    settle()


def poll():
    global doc, seq, last_request
    if (RUN / "finish").exists() or time.monotonic() - last_request > 300:
        return shutdown()
    path = RUN / f"request-{seq + 1}.json"
    if not path.exists():
        return defer(poll)
    seq += 1
    last_request = time.monotonic()
    request = json.loads(path.read_bytes())
    op = request["op"]
    if op == "new":
        check(doc is None and not documents(), "Refusing to switch documents")
        case, size = request["case"], request["size"]
        check(case in ("smoke", "narrow", "stress", "anime", "portrait", "impasto", "photo", "layers",
                       "complex", "soft", "large") and size in (256, 1024, 2048, 4096, 8192), "Invalid fixture")
        doc = APP.createDocument(size, size, "Relay validation", "RGBA", "U8", "", 72.0)
        APP.activeWindow().addView(doc)
        return defer(lambda: prepare(case), 250)
    if op == "inspect":
        return snapshot()
    if op == "close":
        close()
        return defer(closed, 300)
    raise ValueError("Unknown request")


def closed():
    write(closed=not documents())
    defer(poll)


def init():
    if not APP.activeWindow():
        return defer(init, 150)
    import krita_relay_bridge

    plugins = Path(os.environ["KRITA_RELAY_PYKRITA_DIR"]).resolve()
    check(plugins == Path(__file__).resolve().parents[1] == Path(krita_relay_bridge.__file__).resolve().parents[1],
          "Unexpected plugin directory")
    for key in ("ConfigLocation", "AppDataLocation", "CacheLocation", "GenericConfigLocation", "TempLocation"):
        where = QStandardPaths.writableLocation(getattr(QStandardPaths, key))
        check(where and Path(where).resolve().is_relative_to(RUN), "Unexpected host directory")
    check(not documents() and QApplication.platformName() == "windows", "Expected an empty Windows host")
    write(version=APP.version(), ready=True)
    defer(poll)


defer(init, 500)
