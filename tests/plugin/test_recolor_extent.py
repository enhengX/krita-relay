"""Edits made while attaching a source mask, or outside the patch, must stop export."""
import pytest

from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops.common import node_uuid
from krita_relay_bridge.ops.source_guard import mask_pixels

from . import test_recolor_final_state
from .fakes import FakeNode, FakeSelection, new_uuid

batch = test_recolor_final_state.batch
RED = bytes([0, 0, 255, 255])
BLUE = bytes([255, 0, 0, 255])


def _failed(batch, reply, step):
    assert not reply["ok"] and not batch.attempts and batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == step and details["completed"] == step - 1
    failure = details["failed_effect"]
    if step == 1:
        result = batch.doc.rootNode().childNodes()[1]
        mask = batch.source.childNodes()[-1]
        assert failure["phase"] == "recheck_attachments"
        assert failure["created_uuids"] == [node_uuid(result), node_uuid(mask)]
        assert failure["undo_steps_unknown"]
    else:
        assert failure["phase"] == "check_composite" and failure["outcome"] == "not_applied"


@pytest.mark.parametrize("change", ["masked", "unmasked", "weight", "removed", "unchanged"])
def test_second_attachment_checks_raw_source_and_selection(batch, change):
    source = batch.source
    source._bounds = (-3, -1, 4, 1)
    source.pixels = BLUE + bytes([1, 0, 255, 128]) + RED + BLUE
    batch.doc._selection = FakeSelection(-2, -1, 2, 1)
    batch.steps[0]["params"]["use_selection"] = True
    original = source.projectionPixelData

    def projected(*region):
        # Existing layer effects can already make native and projected pixels differ.
        data = bytearray(original(*region))
        data[0] = 0
        for mask in source.childNodes():
            for i, value in enumerate(bytes(mask.pixelData(*region))):
                if value == 0:
                    data[i * 4:i * 4 + 4] = bytes(4)
        return bytes(data)

    def events():
        if not source.childNodes() or change == "unchanged" or len(batch.doc.stack.done) != 2:
            return
        if change == "masked":
            source.pixels = BLUE + BLUE + RED + BLUE
        elif change == "unmasked":
            source.pixels = source.pixels[:8] + BLUE + BLUE
        elif change == "weight":
            batch.doc._selection.mask = bytes([255, 127])
        else:
            batch.doc._selection = None
        batch.doc.stack.push("User edit")

    source.projectionPixelData = projected
    batch.ctx.process_events = events
    reply = batch.run()
    assert len(source.childNodes()) == 1
    if change == "unchanged":
        assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    else:
        _failed(batch, reply, 1)


@pytest.mark.parametrize("change", ["pixels", "hidden", "opacity", "blend", "uuid", "short", "unchanged"])
def test_second_attachment_rechecks_existing_transparency_masks(batch, change):
    source = batch.source
    source._bounds = (-3, -1, 4, 1)
    source.pixels = BLUE + bytes([0, 0, 255, 128]) + RED + BLUE
    batch.steps[0]["params"]["rect"] = dict(x=-2, y=-1, width=2, height=1)
    old = batch.doc.createTransparencyMask("Previous")
    old.setSelection(FakeSelection(-3, -1, 4, 1, default_pixel=255))
    source.addChildNode(old, None)
    original = source.projectionPixelData

    def projected(*region):
        data = bytearray(original(*region))
        for mask in source.childNodes():
            for i, value in enumerate(bytes(mask.pixelData(*region))):
                if not value:
                    data[i * 4:i * 4 + 4] = bytes(4)
        return bytes(data)

    def events():
        # Activate the new mask, then edit the old one at the last event pump.
        if len(source.childNodes()) != 2:
            return
        if not activated:
            activated.append(source.childNodes()[-1])
            batch.doc._active_node = activated[0]
        elif change == "pixels":
            old.source.mask = bytes([255, 255, 0, 255])
        elif change == "hidden":
            old.setVisible(False)
        elif change == "opacity":
            old.setOpacity(150)
        elif change == "blend":
            old._blending = "multiply"
        elif change == "uuid":
            old._uuid = new_uuid()
        elif change == "short":
            old.pixelData = lambda *area: b""

    activated = []
    source.projectionPixelData = projected
    batch.ctx.process_events = events
    reply = batch.run()
    assert len(activated) == 1
    if change == "unchanged":
        assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
        assert old.source.pixel_reads.count((-2, -1, 2, 1)) >= 2
    else:
        _failed(batch, reply, 1)


@pytest.mark.parametrize("when", ["attach", "export"])
@pytest.mark.parametrize("target", ["layer", "mask"])
@pytest.mark.parametrize(("dx", "dy"), [(2, 0), (-2, 0), (0, 2), (0, -2)])
def test_added_pixels_beyond_patch_block_export(batch, when, target, dx, dy):
    x, y = -3, -4
    batch.source._bounds = (x, y, 1, 1)
    left, top = x + min(dx, 0), y + min(dy, 0)
    width, height = abs(dx) + 1, abs(dy) + 1

    def edit():
        if target == "mask":
            mask = batch.source.childNodes()[0].source
            mask.setPixelData(bytes([0, 255, 127]), left, top, width, height)
            if dx < 0 or dy < 0:
                mask.mask = mask.mask[::-1]
        else:
            node = batch.doc.rootNode().childNodes()[1]
            first, last = (node.pixels, BLUE) if dx > 0 or dy > 0 else (BLUE, node.pixels)
            node.setPixelData(first + bytes(4) + last, left, top, width, height)
        batch.doc.stack.push("User edit")

    def events():
        if when == "attach" and batch.source.childNodes() and len(batch.doc.stack.done) == 2:
            edit()

    call = batch.client.call

    def before(op, params=None):
        if when == "export" and op == "doc.export":
            edit()
        return call(op, params)

    batch.ctx.process_events = events
    batch.client.call = before
    _failed(batch, batch.run(), 1 if when == "attach" else 3)


@pytest.mark.parametrize("size", [(4096, 2048), (2**20 + 3, 3), (3, 2**20 + 3)])
def test_mask_uses_selection_extent_and_reads_white_padding_in_bounded_strips(size):
    # Krita can return canvas bounds for the node even when the inverted
    # selection extends off canvas. White pixels in that extent are valid.
    mask = FakeNode("Original", "transparencymask", bounds=(0, 0, 256, 256))
    mask.setSelection(FakeSelection(-2, -2, *size, default_pixel=255))
    reads = []

    def read(x, y, width, height):
        assert 0 < width * height <= 1024 * 1024
        reads.append((x, y, width, height))
        if (x, y, width, height) == (-1, -1, 1, 1):
            return bytes(1)
        return b"\xff" * (width * height)

    mask.pixelData = read
    assert mask_pixels(mask, (-1, -1, 1, 1)) == bytes(1)
    assert sum(w * h for _, _, w, h in reads) == size[0] * size[1] + 1
    assert (-3, -1, 1, 1) in reads  # exterior default, outside the entire selection


def test_unreadable_mask_exterior_stops_export(batch):
    call = batch.client.call

    def before(op, params=None):
        if op == "doc.export":
            mask, = batch.source.childNodes()
            mask.source.setPixelData(bytes([0, 255]), 0, 0, 2, 1)
            read = mask.pixelData
            mask.pixelData = lambda x, *args: b"" if x == 1 else read(x, *args)
        return call(op, params)

    batch.client.call = before
    _failed(batch, batch.run(), 3)


def test_unbounded_mask_extent_rejected_before_read():
    mask = FakeNode("Original", "transparencymask")
    selection = FakeSelection(0, 0, 2**30, 100)
    mask.setSelection(selection)
    with pytest.raises(OpError, match="extent"):
        mask_pixels(mask, (0, 0, 1, 1))
    assert not selection.pixel_reads
