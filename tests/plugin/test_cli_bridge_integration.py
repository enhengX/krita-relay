"""Exercise the CLI through the Bridge with only the socket and libkis replaced."""
import json
import sys
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay.contract.wire import protocol
from krita_relay.ops_client import successful_write
from krita_relay_bridge.dispatch import Dispatcher
from krita_relay_bridge.ops import build_ops
from krita_relay_bridge.ops.common import write_result

from .fakes import FakeDocument, FakeNode, FakeSelection, FakeUndoStack, Selection, make_context, single_document


class _LocalOpsClient:
    def __init__(self, ops):
        self._dispatcher = Dispatcher(ops)
        self.plugin_info = ops["hello"]({"protocol_version": protocol.PROTOCOL_VERSION})

    def handshake(self):
        return self.plugin_info

    def __call__(self, request_id, deadline_mono):
        self.request_id, self.sequence, self.last_write = request_id, 1, None
        self.deadline_mono = deadline_mono
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def call(self, op, params=None):
        self.sequence += 1
        op_id = f"{self.request_id}:{self.sequence}"
        write = op in protocol.WRITE_OPS
        request = protocol.request(op_id, op, params or {}, self.deadline_mono)
        if write:
            request["with_write_evidence"] = True
        reply = self._dispatcher.handle(protocol.decode(protocol.encode(request)), deadline_mono=self.deadline_mono)
        reply = protocol.decode(protocol.encode(reply))
        if not reply["ok"]:
            exc = protocol.OpError(**reply["error"])
            if write:
                exc.details = dict(protocol.write_details(exc.details), op_id=op_id, business_sent=True)
            raise exc
        if write:
            self.last_write = successful_write(reply, op_id)
        return reply["result"]


@pytest.mark.parametrize("direction,steps,expected,top", [
    ("undo", 1, 1, "Crop"), ("undo", 5, 2, None), ("redo", 5, 1, "Scale"),
])
def test_actual_cli_maps_real_undo_ops_to_required_envelope(monkeypatch, tmp_path, capsys,
                                                          direction, steps, expected, top):
    document = FakeDocument()
    stack = FakeUndoStack(("Crop", "Scale"))
    if direction == "redo":
        stack.done, stack.undone = ["Crop"], ["Scale"]
    fake_app = single_document(document, stack)
    ops = build_ops(make_context(fake_app))

    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(kernel, "OpsClient", _LocalOpsClient(ops))
    assert app.main(["undo", "+" + direction, "--steps", str(steps)]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["result"]["performed"] == expected
    assert envelope["result"]["undo_command"] == top
    assert set(envelope["result"]) == {"document_id", "performed", "undo_command", "summary"}


def test_cli_retains_empty_command_for_known_unnamed_history(monkeypatch, tmp_path, capsys):
    document = FakeDocument()
    stack = FakeUndoStack()
    fake_app = single_document(document, stack)
    ctx = make_context(fake_app)
    ops = build_ops(ctx)
    doc_id, _ = ctx.documents.resolve(None)
    for _ in range(2):
        document.setSelection(None)
        write_result(ctx, doc_id, document, 1)

    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(kernel, "OpsClient", _LocalOpsClient(ops))
    assert app.main(["undo", "+undo"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["undo_command"] == ""


@pytest.fixture
def edit_document(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    pixels = bytes((0, 0, 255, 255, 255, 0, 0, 255)) * 32
    layer = FakeNode("Photo", bounds=(0, 0, 8, 8), pixels=pixels)
    doc = FakeDocument(width=8, height=8, layers=[layer], active_node=layer)
    ops = build_ops(make_context(single_document(doc), confine_cache_paths=True))
    monkeypatch.setattr(kernel, "OpsClient", _LocalOpsClient(ops))

    def run(*args):
        code = app.main(list(args))
        response = json.loads(capsys.readouterr().out)
        assert code == 0 and response["ok"], response
        return response["result"]

    return doc, layer, run


@pytest.mark.parametrize("failure", ["scale_overflow", "decode_memory", "convert_memory", "resize_memory", "resize_cv"])
def test_import_failure_keeps_the_successful_batch_prefix(edit_document, capsys, tmp_path, monkeypatch, failure):
    import cv2
    from krita_relay.imaging import pixels

    doc, layer, _ = edit_document
    image = tmp_path / "pair.ppm"
    image.write_bytes(b"P6\n2 1\n255\n" + bytes(6))

    def fail(*args, **kwargs):
        if failure == "resize_cv":
            raise cv2.error("internal resize error")
        raise MemoryError("allocation failed")

    if failure == "decode_memory":
        monkeypatch.setattr(cv2, "imdecode", fail)
    elif failure == "convert_memory":
        monkeypatch.setattr(pixels, "from_cv_image", fail)
    elif failure.startswith("resize"):
        monkeypatch.setattr(cv2, "resize", fail)
    scale = 1e308 if failure == "scale_overflow" else 1.5
    steps = [{"domain": "adjust", "command": "+monochrome"},
             {"domain": "layer", "command": "+import", "params": {"path": str(image), "scale": scale}},
             {"domain": "geometry", "command": "+crop", "params": {"x": 0, "y": 0, "width": 2, "height": 2}}]
    assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == (protocol.INVALID_PARAMS if failure == "scale_overflow" else protocol.OPERATION_FAILED)
    assert doc.rootNode().childNodes() == [layer] and doc.width() == doc.height() == 8
    details = error["details"]
    assert details["failed_step"] == 2 and len(layer.childNodes()) == 1
    assert details["completed"] == len(details["results"]) == details["confirmed_undo_steps"] == 1
    assert details["undo_steps"] == len(doc.stack.done) == 1 and not details["undo_steps_unknown"]
    failed = details["failed_effect"]
    assert failed["outcome"] == "not_applied" and not failed["business_sent"] and failed["op_id"] is None


def test_failed_initial_batch_document_lookup_reports_zero_steps(edit_document, capsys):
    doc, layer, _ = edit_document
    doc_id = "doc-" + "f" * 32 + "-1"
    steps = [{"domain": "adjust", "command": "+monochrome"}]
    assert app.main(["batch", "--steps", json.dumps(steps), "--doc", doc_id]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    details = error["details"]
    assert details["document_id"] == doc_id and details["failed_step"] == 1
    assert details["completed"] == details["confirmed_undo_steps"] == details["undo_steps"] == 0
    assert not details["results"] and not layer.childNodes() and not doc.stack.done
    failed = details["failed_effect"]
    assert failed["outcome"] == "not_applied" and not failed["business_sent"] and failed["op_id"] is None


def test_cli_creates_monochrome_mask_without_consuming_selection(edit_document):
    doc, layer, run = edit_document
    doc._selection = selection = FakeSelection(1, 2, 3, 4)
    selection.mask = bytes(range(12))
    result = run("adjust", "+monochrome")
    mask, = layer.childNodes()
    assert mask.source is not selection and mask.source.mask == selection.mask
    assert mask.source._v == selection._v and doc.selection() is selection
    assert mask.filter().configuration().props["s"] == -100
    assert result["uuid"] == mask.uniqueId().toString().strip("{}")
    assert result["undo_steps"] == 1
    run("adjust", "+monochrome", "--ignore-selection")
    assert layer.childNodes()[-1].source is layer


def test_sample_color_reads_one_composite_pixel_or_named_layer(edit_document):
    doc, layer, run = edit_document
    doc.rootNode().pixels = bytes((0, 0, 0, 0)) * 63 + bytes((3, 2, 1, 128))
    sampled = run("canvas", "+sample-color", "--x", "1000", "--y", "1000", "--coord-space", "norm1000")
    assert sampled["region"] == {"x": 7, "y": 7, "width": 1, "height": 1}
    assert sampled["color"] == "#010203" and sampled["rgba"] == [1, 2, 3, 128]
    assert sampled["layer"] is None
    source = run("canvas", "+sample-color", "--x", "7", "--y", "7", "--layer", "Photo")
    assert source["color"] == "#0000FF" and source["layer"] == layer.uniqueId().toString().strip("{}")
    assert not doc.stack.done and not (protocol.cache_dir() / "pixels").exists()


def test_find_then_replace_clipped_layer_region_with_same_tolerance(edit_document):
    doc, layer, run = edit_document
    layer._bounds = (2, 3, 5, 2)
    red, near, black = bytes((0, 0, 255, 255)), bytes((1, 2, 253, 255)), bytes((0, 0, 0, 255))
    layer.pixels = original = red + black + black + near + red + black * 3 + red + black
    result = run("canvas", "+find-color", "--layer", "Photo", "--color", "#ff0000",
                 "--region", '{"x":1,"y":3,"width":7,"height":3}', "--tolerance", "2", "--limit", "1")
    assert result["region"] == {"x": 2, "y": 3, "width": 5, "height": 2}
    assert result["regions_found"] == 2 and result["matched_pixels"] == 4 and result["coverage"] == 0.4
    rect = {"x": 5, "y": 3, "width": 2, "height": 2}
    assert result["matches"] == [{"rect": rect, "pixels": 3, "sample_point": {"x": 5, "y": 3}}]
    sampled = run("canvas", "+sample-color", "--layer", "Photo", "--x", "5", "--y", "3")
    rgb = bytes.fromhex(sampled["color"][1:])
    assert all(abs(channel - target) <= 2 for channel, target in zip(rgb, (255, 0, 0)))
    assert not doc.stack.done
    edit = run("adjust", "+replace-color", "--layer", result["layer"], "--rect", json.dumps(rect),
               "--source-color", "#ff0000", "--tolerance", "2", "--target-color", "#808080")
    assert edit["bounds"] == rect and layer.pixels == original
    assert doc.activeNode().pixels == bytes((128, 128, 128, 255)) * 3 + bytes(4)
    assert edit["changed_pixels"] == 3
    assert edit["undo_steps"] == len(doc.stack.done) == 1


def test_replace_color_respects_soft_selection_and_transparency(edit_document):
    doc, layer, run = edit_document
    layer.pixels = original = bytes((0, 0, 0, 128)) * 64
    doc._selection = FakeSelection(0, 0, 2, 1)
    doc._selection.mask = bytes([255, 128])
    result = run("adjust", "+replace-color", "--source-color", "#000000",
                 "--target-color", "#FFFFFF", "--use-selection")
    assert doc.activeNode().pixels == bytes([255, 255, 255, 128, 128, 128, 128, 128])
    assert result["bounds"] == dict(x=0, y=0, width=2, height=1)
    assert layer.pixels == original and result["undo_steps"] == 2
    assert layer.childNodes()[0].type() == "transparencymask"


@pytest.mark.parametrize("command", ["+replace-color", "+recolor"])
@pytest.mark.parametrize("weights", [bytes([255]), bytes([255, 0, 128])], ids=["one-pixel", "soft-hole"])
def test_local_recolor_selection(edit_document, command, weights):
    doc, layer, run = edit_document
    layer.pixels = original = bytes([0, 0, 255, 128]) * 64
    doc._selection = selection = FakeSelection(1, 2, len(weights), 1)
    selection.mask = weights
    result = run("adjust", command, "--source-color", "#ff0000", "--target-color", "#00ff00",
                 "--use-selection")

    assert layer.pixels == original and doc.selection() is selection
    assert selection.mask == weights and not selection.calls
    assert len(doc.stack.done) == result["undo_steps"] == 2
    assert not list((protocol.cache_dir() / "pixels").iterdir())
    patch = doc.activeNode()
    assert doc.rootNode().childNodes() == [layer, patch]
    mask, = layer.childNodes()
    assert mask.type() == "transparencymask"
    hidden = {2 * 8 + 1 + offset for offset, weight in enumerate(weights) if weight}
    expected_mask = bytes(0 if i in hidden else 255 for i in range(64))
    actual = bytes(mask.pixelData(0, 0, 8, 8))
    assert actual == expected_mask
    assert result["bounds"] == dict(x=1, y=2, width=len(weights), height=1)
    assert result["changed_pixels"] == len(hidden)
    expected = bytes([0, 255, 0, 128]) + bytes(4) + bytes([0, 128, 127, 128])
    assert patch.pixels == expected[:4 * len(weights)]


@pytest.mark.parametrize("command", ["+replace-color", "+recolor"])
def test_local_recolor_inverted_selection_spans_negative_coordinates(edit_document, command):
    doc, layer, run = edit_document
    layer._bounds = (-2, 3, 4, 1)
    red = bytes((0, 0, 255, 255))
    translucent = bytes((0, 0, 255, 128))
    layer.pixels = original = red + translucent * 2 + red
    doc._selection = selection = FakeSelection(-1, 3, 1, 1, default_pixel=255)
    selection.mask = bytes([0])
    edit = run("adjust", command, "--source-color", "#ff0000", "--target-color", "#00ff00",
               "--use-selection")
    assert edit["bounds"] == dict(x=-2, y=3, width=4, height=1)
    assert edit["changed_pixels"] == 3 and edit["undo_steps"] == len(doc.stack.done) == 2
    green = bytes((0, 255, 0, 255))
    assert doc.activeNode().pixels == green + bytes(4) + bytes((0, 255, 0, 128)) + green
    mask, = layer.childNodes()
    assert bytes(mask.pixelData(-2, 3, 4, 1)) == bytes((255, 255, 0, 255))
    assert layer.pixels == original and doc.selection() is selection and not selection.calls
    assert bytes(selection.pixelData(-2, 3, 4, 1)) == bytes((255, 0, 255, 255))


def test_canvas_native_u16_and_rounded_rgb_matching(edit_document):
    import struct

    doc, _, run = edit_document
    doc._color = doc.rootNode()._color = ("RGBA", "U16", doc.colorProfile())
    doc.rootNode().pixels = struct.pack("<4H", 1, 32768, 65535, 1024) * 64
    sample = run("canvas", "+sample-color", "--x", "1", "--y", "0")
    assert sample["rgba"] == [65535, 32768, 1, 1024] and sample["color"] == "#FF8000"
    result = run("canvas", "+find-color", "--color", sample["color"])
    assert result["matched_pixels"] == 64


def test_canvas_analysis_excludes_fully_transparent_pixels(edit_document):
    doc, _, run = edit_document
    white, black, clear = bytes([255] * 4), bytes((0, 0, 0, 110)), bytes(4)
    doc.rootNode().pixels = (white + black + clear * 2) * 16
    stats = run("canvas", "+analyze", "--region", '{"x":0,"y":0,"width":4,"height":1}')
    assert stats["visible_pixels"] == 2 and stats["coverage"] == 0.5
    assert stats["brightness"] == stats["contrast"] == 127.5
    assert stats["palette"] == [{"color": "#000000", "pixels": 1}, {"color": "#FFFFFF", "pixels": 1}]
    empty = run("canvas", "+analyze", "--region", '{"x":2,"y":0,"width":2,"height":1}')
    assert empty["brightness"] is None and empty["contrast"] is None and empty["palette"] == []
    match = run("canvas", "+find-color", "--color", "#000000")
    assert match["matched_pixels"] == 16
    missing = run("canvas", "+find-color", "--color", "#888888")
    assert missing["matches"] == [] and missing["regions_found"] == missing["matched_pixels"] == 0
    assert not doc.stack.done


def test_batch_keeps_completed_steps_and_stops_on_first_execution_error(edit_document, capsys):
    doc, layer, _ = edit_document
    steps = [
        {"domain": "adjust", "command": "+replace-color", "layer": "Photo",
         "params": {"source_color": "#FF0000", "target_color": "#FFFFFF"}},
        {"domain": "adjust", "command": "+replace-color",
         "params": {"source_color": "#FF0000", "target_color": "#000000"}},
        {"domain": "adjust", "command": "+enhance"},
    ]
    assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == protocol.INVALID_PARAMS and "no visible" in error["message"]
    details = error["details"]
    assert details["failed_step"] == 2 and details["completed"] == details["undo_steps"] == 1
    assert details["results"][0]["document_id"] == details["document_id"]
    assert details["confirmed_undo_steps"] == 1
    assert details["failed_effect"]["outcome"] == "not_applied"
    assert details["failed_effect"]["op_id"] is None
    assert doc.rootNode().childNodes() == [layer, doc.activeNode()] and len(doc.stack.done) == 1


@pytest.mark.parametrize("mode", ["auto", "backlight"])
def test_cli_enhance_adjusts_midtones_on_a_new_layer(edit_document, mode):
    doc, layer, run = edit_document
    layer.pixels = original = bytes((64, 64, 64, 255, 192, 192, 192, 255)) * 32
    result = run("adjust", "+enhance", "--mode", mode)
    adjusted = doc.activeNode()
    assert doc.rootNode().childNodes() == [layer, adjusted] and layer.pixels == original
    assert result["undo_steps"] == len(doc.stack.done) == 1
    if mode == "auto":
        assert 0 < adjusted.pixels[0] < 64
    else:
        assert 64 < adjusted.pixels[0] < 192
    assert 192 < adjusted.pixels[4] < 255
    assert set(adjusted.pixels[3::4]) == {255}


def test_cli_recolor_clips_a_document_rectangle_to_the_offset_layer(edit_document):
    doc, layer, run = edit_document
    layer._bounds = (2, 1, 4, 4)
    layer.pixels = original = layer.pixels[:64]
    rect = {"x": 1, "y": 2, "width": 3, "height": 4}
    result = run("adjust", "+recolor", "--source-color", "#ff0000", "--target-color", "#00ff00",
                 "--rect", json.dumps(rect))
    assert result["bounds"] == dict(x=2, y=2, width=1, height=3)
    assert doc.activeNode().pixels == bytes((0, 255, 0, 255)) * 3
    assert layer.pixels == original and not layer.childNodes()
    assert result["undo_steps"] == len(doc.stack.done) == 1


def test_cli_recolor_preserves_pixels_outside_a_translucent_rectangle(edit_document):
    doc, layer, run = edit_document
    layer.pixels = original = bytes((0, 0, 255, 128)) + layer.pixels[4:]
    result = run("adjust", "+recolor", "--source-color", "#ff0000", "--target-color", "#00ff00",
                 "--rect", '{"x":0,"y":0,"width":1,"height":1}')
    assert doc.activeNode().pixels == bytes((0, 255, 0, 128))
    mask, = layer.childNodes()
    assert layer.pixels == original and mask.type() == "transparencymask"
    assert bytes(mask.pixelData(0, 0, 8, 8)) == bytes((0,)) + bytes((255,)) * 63
    assert result["undo_steps"] == len(doc.stack.done) == 2


def test_cli_keep_color_respects_soft_selection_values_and_holes(edit_document):
    doc, layer, run = edit_document
    original = layer.pixels
    doc._selection = selection = FakeSelection(2, 3, 3, 1)
    selection.mask = bytes((255, 0, 128))
    result = run("adjust", "+keep-color", "--use-selection")
    pixels = doc.activeNode().pixels
    offset = (3 * 8 + 2) * 4
    assert pixels[offset:offset + 4] == original[offset:offset + 4]
    assert pixels[offset + 4:offset + 8] == bytes((29, 29, 29, 255))
    assert pixels[offset + 8:offset + 12] == bytes((38, 38, 166, 255))
    assert pixels[:4] == bytes((76, 76, 76, 255))
    assert layer.pixels == original and doc.selection() is selection and not selection.calls
    assert result["undo_steps"] == len(doc.stack.done) == 1


def test_cli_keep_color_needs_a_selection_before_writing(edit_document, capsys):
    doc, layer, _ = edit_document
    assert app.main(["adjust", "+keep-color", "--use-selection"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == protocol.INVALID_PARAMS and "select" in error["message"].lower()
    assert doc.rootNode().childNodes() == [layer] and not doc.stack.done


@pytest.mark.parametrize("command,gray_output", [
    (["+remove-background"], bytes((100, 100, 100, 255))),
    (["+line-art", "--paper", "150"], bytes((0, 0, 0, 85))),
])
def test_cli_extracts_transparency_and_masks_the_unmodified_source(edit_document, command, gray_output):
    doc, layer, run = edit_document
    layer.pixels = original = (bytes((255, 255, 255, 255)) * 3 + bytes((100, 100, 100, 255)) * 5) * 8
    result = run("layer", *command)
    copy = doc.activeNode()
    assert copy.pixels == (bytes(12) + gray_output * 5) * 8
    assert doc.rootNode().childNodes() == [layer, copy] and layer.pixels == original
    mask, = layer.childNodes()
    assert mask.type() == "transparencymask" and bytes(mask.pixelData(0, 0, 8, 8)) == bytes(64)
    assert result["source_layer"] == layer.uniqueId().toString().strip("{}")
    assert result["source_mask"] == mask.uniqueId().toString().strip("{}")
    assert result["undo_steps"] == len(doc.stack.done) == 2


@pytest.mark.parametrize("style", ["mosaic", "blur"])
def test_cli_creates_a_local_patch_and_keeps_source_pixels(edit_document, style):
    doc, layer, run = edit_document
    original = layer.pixels
    rect = {"x": 2, "y": 1, "width": 4, "height": 6}
    result = run("retouch", "+pixelate", "--style", style, "--rect", json.dumps(rect))
    assert result["bounds"] == rect
    patch = doc.activeNode()
    assert doc.rootNode().childNodes() == [layer, patch] and layer.pixels == original
    assert result["source_layer"] == layer.uniqueId().toString().strip("{}")
    assert all(0 < value < 255 for value in patch.pixels[0::4])
    assert set(patch.pixels[3::4]) == {255} and result["undo_steps"] == 1


def test_cli_groups_rect_and_arrow_on_one_layer_and_text_on_another(edit_document, qapp):
    doc, layer, run = edit_document
    items = [
        {"kind": "rect", "rect": {"x": 1, "y": 1, "width": 3, "height": 4}},
        {"kind": "arrow", "from_point": {"x": 7, "y": 1}, "to_point": {"x": 4, "y": 1}},
    ]
    shapes = run("annotate", "+shape", "--items", json.dumps(items))
    text = run("annotate", "+text", "--text", "保存", "--x", "2", "--y", "3")
    base, first, second = doc.rootNode().childNodes()
    assert base is layer and any(first.pixels) and any(second.pixels)
    assert first.uniqueId().toString().strip("{}") == shapes["uuid"]
    assert second.uniqueId().toString().strip("{}") == text["uuid"]
    assert shapes["undo_steps"] == text["undo_steps"] == 1


def test_cli_spotlight_draws_one_uniform_overlay_outside_the_source(edit_document, qapp):
    doc, layer, run = edit_document
    original = layer.pixels
    rect = {"x": 2, "y": 2, "width": 4, "height": 4}
    result = run("annotate", "+spotlight", "--rect", json.dumps(rect), "--stroke-width", "1")
    overlay = doc.activeNode()
    assert doc.rootNode().childNodes() == [layer, overlay] and layer.pixels == original
    assert result["undo_steps"] == 1
    bounds = result["bounds"]

    def sample(x, y):
        offset = ((y - bounds["y"]) * bounds["width"] + x - bounds["x"]) * 4
        return overlay.pixels[offset:offset + 4]

    assert sample(0, 0) == sample(0, 2) == sample(7, 7) == bytes((0, 0, 0, 153))
    assert sample(1, 2) == bytes((79, 213, 255, 255))
    assert sample(2, 2) == sample(5, 5) == bytes(4)


@pytest.mark.parametrize("options,expected", [
    (["--border-width", "1"], {"x": 2, "y": 0, "width": 6, "height": 4}),
    (["--border-width", "0", "--x", "500", "--y", "500"], {"x": 4, "y": 4, "width": 4, "height": 2}),
])
def test_cli_magnify_preserves_composite_pixels_and_adds_one_inset(edit_document, options, expected):
    doc, layer, run = edit_document
    original = layer.pixels
    first, second = bytes((20, 40, 60, 0)), bytes((80, 100, 120, 128))
    root = doc.rootNode()
    root.pixels = (first + second) * 32
    rect = {"x": 0, "y": 0, "width": 250, "height": 125}
    result = run("annotate", "+magnify", "--coord-space", "norm1000", "--rect", json.dumps(rect), *options)
    inset = doc.activeNode()
    assert root.childNodes() == [layer, inset] and layer.pixels == original
    assert root.projection_reads == 1 and layer.projection_reads == 0
    assert result["source_rect"] == {"x": 0, "y": 0, "width": 2, "height": 1}
    assert result["bounds"] == expected and result["undo_steps"] == 1
    row = first * 2 + second * 2
    if expected["width"] == 6:
        white = bytes((255,)) * 4
        assert inset.pixels == white * 6 + (white + row + white) * 2 + white * 6
    else:
        assert inset.pixels == row * 2


@pytest.mark.parametrize("accepted", [False, True])
def test_batch_failed_mask_keeps_only_verified_effect(edit_document, capsys, accepted):
    doc, source, _ = edit_document
    source.pixels = bytes((0, 0, 255, 128)) * 64
    attempts = []

    def fail(mask, anchor):
        attempts.append(mask.type())
        return accepted

    source.addChildNode = fail
    steps = [{"domain": "adjust", "command": "+replace-color", "layer": "Photo",
              "params": {"source_color": "#FF0000", "target_color": "#00FF00"}},
             {"domain": "adjust", "command": "+monochrome", "layer": "Photo"}]
    assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    response = json.loads(capsys.readouterr().out)
    d = response["error"]["details"]
    assert d["completed"] == d["undo_steps"] == 0 and d["results"] == []
    assert d["failed_step"] == 1 and d["confirmed_undo_steps"] == 1
    f = d["failed_effect"]
    assert f["outcome"] == "partial" and f["phase"] == "attach_source_mask"
    assert f["confirmed_undo_steps"] == 1 and f["last_action_unknown"] is accepted
    assert f["document_id"] == d["document_id"] and f["business_sent"]
    assert f["op_id"].startswith(response["request_id"] + ":")
    assert f["created_uuids"] == [doc.activeNode().uniqueId().toString().strip("{}")]
    assert doc.stack.done == ["Add Layer"] and not source.childNodes()
    assert attempts == ["transparencymask"]


def test_legacy_client_success_has_no_extra_fields():
    layer = FakeNode("Photo")
    doc = FakeDocument(layers=[layer], active_node=layer)
    dispatcher = Dispatcher(build_ops(make_context(single_document(doc))))
    reply = dispatcher.handle({"id": "old:2", "op": "filter.create_mask",
                               "params": {"name": "mono"}})
    assert set(reply) == {"id", "ok", "result"} and reply["ok"]
    assert "confirmed_undo_steps" not in reply["result"]


@pytest.mark.parametrize("fault", ["old", "missing", "paint"])
@pytest.mark.parametrize("command", ["+recolor", "+replace-color"])
def test_local_adjustment_never_falls_back(edit_document, capsys, monkeypatch, fault, command):
    doc, layer, _ = edit_document
    client = kernel.OpsClient
    calls = []
    original = client.call
    if fault == "old":
        client.plugin_info.pop("features", None)

    def inject(op, params=None):
        calls.append(op)
        answer = original(op, params)
        if op == "node.read_pixels":
            if fault == "missing":
                answer.pop("source_guard", None)
            if fault == "paint":
                layer.pixels = bytes(4) + layer.pixels[4:]
        return answer

    monkeypatch.setattr(client, "call", inject)
    assert app.main(["adjust", command, "--source-color", "#ff0000",
                     "--target-color", "#00ff00"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "node.create" not in calls
    assert not doc.stack.done and doc.rootNode().childNodes() == [layer]
    if fault == "paint":
        assert calls[-1] == "node.create_patch" and error["code"] == protocol.STALE_SOURCE
        assert error["details"]["outcome"] == "not_applied"
    else:
        assert "node.create_patch" not in calls and error["code"] == protocol.PROTOCOL_MISMATCH
        assert error["details"]["outcome"] == "not_applied"
        assert error["details"]["business_sent"] is False
        if fault == "old":
            assert "node.read_pixels" not in calls


def test_recolor_keeps_an_intervening_stroke_outside_read_region(edit_document, monkeypatch):
    doc, layer, run = edit_document
    doc._selection = FakeSelection(2, 0, 1, 1)
    direct = kernel.OpsClient.call
    stroke = bytes([40, 20, 0, 255])

    def edit_between_requests(op, params=None):
        if op == "node.create_patch":
            assert params["source_guard"]["region"] == [2, 0, 1, 1]
            layer.pixels = stroke + layer.pixels[4:]
        return direct(op, params)

    monkeypatch.setattr(kernel.OpsClient, "call", edit_between_requests)
    result = run("adjust", "+replace-color", "--source-color", "#FF0000",
                 "--target-color", "#00FF00", "--use-selection")
    assert result["bounds"] == dict(x=2, y=0, width=1, height=1)
    assert layer.pixels[:4] == stroke and not layer.childNodes()


def test_recolor_native_u16(edit_document):
    import struct
    doc, layer, run = edit_document
    layer._color = doc._color = doc.rootNode()._color = ("RGBA", "U16", doc.colorProfile())
    layer.pixels = struct.pack("<4H", 1, 0, 0, 65534) * 64
    result = run("adjust", "+replace-color", "--source-color", "#000000", "--target-color", "#000000")
    assert result["changed_pixels"] == 64 and result["undo_steps"] == 2
    assert doc.activeNode().pixels == struct.pack("<4H", 0, 0, 0, 65534) * 64


def test_recolor_noop_in_batch(edit_document):
    doc, layer, run = edit_document
    steps = [dict(domain="adjust", command="+replace-color",
                  params=dict(source_color="#FF0000", target_color="#FF0000"))]
    batch = run("batch", "--steps", json.dumps(steps))
    step, = batch["results"]
    assert batch["completed"] == 1 and batch["undo_steps"] == step["changed_pixels"] == 0
    assert step["bounds"] is None and "uuid" not in step
    assert doc.activeNode() is layer and not doc.stack.done and not layer.childNodes()


def test_no_sparse_fallback_to_guard_only_bridge(edit_document, capsys):
    doc, layer, _ = edit_document
    kernel.OpsClient.plugin_info["features"] = ["source_guard_v1"]
    assert app.main(["adjust", "+replace-color", "--source-color", "#FF0000",
                     "--target-color", "#00FF00"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == protocol.PROTOCOL_MISMATCH
    assert not doc.stack.done and layer.projection_reads == 0
