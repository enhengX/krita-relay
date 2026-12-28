"""Late Krita events must not turn an invalid recolor into a successful export."""
import json
import sys
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay_bridge import protocol
from krita_relay_bridge.ops import build_ops
from krita_relay_bridge.ops.common import node_uuid

from .fakes import FakeDocument, FakeInfoObject, FakeNode, Selection, make_context, new_uuid, single_document, write_valid_image
from .test_cli_bridge_integration import _LocalOpsClient
from .test_write_outcome_regressions import _document, _write


@pytest.fixture
def batch(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection, InfoObject=FakeInfoObject))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    source = FakeNode("Photo", bounds=(0, 0, 1, 1), pixels=bytes([0, 0, 255, 128]))
    source.layerStyleToAsl = lambda: ""
    doc = FakeDocument(layers=[source], active_node=source)
    ctx = make_context(single_document(doc), confine_cache_paths=True)
    client = _LocalOpsClient(build_ops(ctx))
    monkeypatch.setattr(kernel, "OpsClient", client)

    dest = tmp_path / "existing.png"
    dest.write_bytes(b"old")
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda flag: setattr(doc, "_batch", flag)
    attempts = []
    written = []

    def export(path, info):
        attempts.append(path)
        written.append(write_valid_image(path, doc.width(), doc.height(), color=0xFF00FF00))
        return True

    doc.exportImage = export
    steps = [
        dict(domain="adjust", command="+replace-color", layer="Photo",
             params=dict(source_color="#ff0000", target_color="#00ff00")),
        dict(domain="canvas", command="+analyze", layer="Photo"),
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]

    def run():
        code = app.main(["batch", "--steps", json.dumps(steps)])
        reply = json.loads(capsys.readouterr().out)
        assert code == int(not reply["ok"])
        return reply

    return SimpleNamespace(doc=doc, source=source, ctx=ctx, client=client, dest=dest, attempts=attempts,
                           written=written, steps=steps, run=run)


@pytest.mark.parametrize("alpha", [255, 128])
def test_unchanged_result_can_still_be_exported(batch, alpha):
    batch.source.pixels = bytes([0, 0, 255, alpha])
    reply = batch.run()
    assert reply["ok"] and reply["result"]["completed"] == 3
    assert len(batch.attempts) == 1 and batch.dest.read_bytes() == batch.written[-1]
    assert reply["result"]["results"][0]["undo_steps"] == len(batch.doc.stack.done) == 1 + (alpha < 255)
    assert not batch.doc.batchmode()


def test_fast_png_is_scoped_to_one_export_after_recolor(batch):
    compressions = []

    def capture(path, info):
        compressions.append(info.property("compression"))
        write_valid_image(path, batch.doc.width(), batch.doc.height(), color=0xFF00FF00)
        return True

    batch.doc.exportImage = capture
    export = batch.steps[-1]
    batch.steps.extend([dict(export, params=dict(export["params"], fast_png=True)), export])
    reply = batch.run()
    assert reply["ok"] and reply["result"]["completed"] == 5
    assert compressions == [None, 1, None]
    assert len(batch.doc.stack.done) == reply["result"]["undo_steps"] == 2
    assert not batch.doc.batchmode()


def _disturb(doc, source, change):
    result = doc.rootNode().childNodes()[1]
    if change == "hidden":
        result.setVisible(False)
    elif change == "opacity":
        result.setOpacity(120)
    elif change == "blend":
        result.setBlendingMode("multiply")
    elif change == "inherit":
        result._inherit_alpha = True
    elif change == "pixels":
        result.pixels = bytes(len(result.pixels))
    elif change == "style":
        source.layerStyleToAsl = lambda: "<late-style/>"
    elif change == "result_style":
        result.layerStyleToAsl = lambda: "<late-style/>"
    elif change == "mask_disabled":
        source.childNodes()[0].setVisible(False)
    elif change == "mask_cleared":
        source.childNodes()[0].source.mask = b"\xff"
    elif change == "mask_outside":
        source.childNodes()[0].source.default_pixel = 0
    else:
        raise AssertionError(change)


@pytest.mark.parametrize(("alpha", "change"), [
    (255, "hidden"), (255, "pixels"), (255, "blend"), (255, "inherit"),
    (128, "hidden"), (128, "pixels"), (128, "opacity"), (128, "mask_disabled"),
    (128, "mask_cleared"), (128, "mask_outside"),
])
def test_corrupted_last_attachment_stops_batch_with_write_evidence(batch, alpha, change):
    batch.source.pixels = bytes([0, 0, 255, alpha])
    created = []

    def events():
        masks = batch.source.childNodes()
        layers = batch.doc.rootNode().childNodes()
        if len(layers) == 2 and len(masks) == int(alpha < 255) and not created:
            created.extend(node_uuid(node) for node in [layers[1], *masks])
            _disturb(batch.doc, batch.source, change)

    batch.ctx.process_events = events
    reply = batch.run()
    assert len(created) == 1 + (alpha < 255)
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert not reply["ok"]
    details = reply["error"]["details"]
    assert details["completed"] == 0 and details["failed_step"] == 1
    failure = details["failed_effect"]
    assert failure["phase"] == "recheck_attachments"
    assert failure["created_uuids"] == created
    assert failure["outcome"] in ("partial", "applied")
    assert failure["confirmed_undo_steps"] == len(created) or failure["undo_steps_unknown"]


@pytest.mark.parametrize(("when", "change"), [
    ("analysis", "style"), ("analysis", "result_style"), ("analysis", "pixels"),
    ("export", "hidden"), ("export", "mask_disabled"), ("export", "mask_cleared"),
])
def test_batch_revalidates_live_recolor_before_overwriting_file(batch, monkeypatch, when, change):
    call = batch.client.call
    changed = []

    def inject(op, params=None):
        if when == "export" and op == "doc.export":
            _disturb(batch.doc, batch.source, change)
            changed.append(change)
        result = call(op, params)
        if when == "analysis" and op == "node.read_pixels" and batch.source.childNodes():
            _disturb(batch.doc, batch.source, change)
            changed.append(change)
        return result

    monkeypatch.setattr(batch.client, "call", inject)
    reply = batch.run()
    assert changed == [change]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert not reply["ok"] and not batch.doc.batchmode()
    details = reply["error"]["details"]
    assert details["failed_step"] == 3 and details["completed"] == len(details["results"]) == 2
    assert details["undo_steps"] == len(batch.doc.stack.done) == 2
    assert details["failed_effect"]["outcome"] == "not_applied"


@pytest.mark.parametrize("alpha", [255, 128])
@pytest.mark.parametrize("fast_png", [False, True])
def test_changed_source_projection_blocks_export(batch, alpha, fast_png):
    batch.steps[-1]["params"]["fast_png"] = fast_png
    batch.source.pixels = bytes([0, 0, 255, alpha])
    call = batch.client.call

    def before_export(op, params=None):
        if op == "doc.export":
            batch.source.pixels = bytes(4)
        return call(op, params)

    batch.client.call = before_export
    reply = batch.run()
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"
    assert not batch.attempts and batch.dest.read_bytes() == b"old"


@pytest.mark.parametrize("alpha", [128, 255])
@pytest.mark.parametrize("change", ["none", "overlap", "reorder", "foreign", "older_pixels", "older_mask"])
def test_repeated_recolors_on_one_source_require_disjoint_verified_layers(batch, alpha, change):
    batch.source._bounds = (0, 0, 2, 1)
    batch.source.pixels = bytes([0, 0, 255, alpha]) * 2
    original = batch.steps[0]

    def replace(x):
        rect = dict(x=x, y=0, width=1, height=1)
        return dict(original, params=dict(original["params"], rect=rect))

    batch.steps[:2] = [replace(0), replace(0 if change == "overlap" else 1)]
    call = batch.client.call

    def before_export(op, params=None):
        if op == "doc.export":
            root = batch.doc.rootNode()
            _, newer, older = root.childNodes()
            if change == "foreign":
                root.addChildNode(batch.doc.createNode("Foreign", "paintlayer"), newer)
            elif change == "reorder":
                root._children[1:] = [older, newer]
            elif change == "older_pixels":
                older.pixels = bytes(4)
            elif change == "older_mask" and alpha < 255:
                batch.source.childNodes()[0].source.mask = b"\xff"
        return call(op, params)

    batch.client.call = before_export
    reply = batch.run()
    if change == "none" or change == "older_mask" and alpha == 255:
        assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    else:
        assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"
        assert not batch.attempts and batch.dest.read_bytes() == b"old"


@pytest.mark.parametrize("reorder", [False, True])
def test_recolor_on_newer_sibling_accounts_for_all_verified_intervening_layers(batch, reorder):
    batch.source._bounds = (0, 0, 2, 1)
    batch.source.pixels *= 2
    first = batch.steps[0]

    def replace(name, x):
        return dict(first, params=dict(first["params"], name=name, rect=dict(x=x, y=0, width=1, height=1)))

    batch.steps[:2] = [
        replace("Left", 0), replace("Right", 1),
        dict(domain="adjust", command="+replace-color", layer="Right",
             params=dict(source_color="#00ff00", target_color="#0000ff", name="Right blue")),
    ]
    call = batch.client.call

    def inject(op, params=None):
        if op == "doc.export" and reorder:
            root = batch.doc.rootNode()
            _, right, blue, left = root.childNodes()
            root._children[1:] = [right, left, blue]
        return call(op, params)

    batch.client.call = inject
    reply = batch.run()
    if reorder:
        assert reply["error"]["details"]["failed_step"] == 4
        assert batch.dest.read_bytes() == b"old"
    else:
        assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]


def test_old_bridge_rejected_before_writes_only_when_export_follows_recolor(batch):
    batch.client.plugin_info["features"] = ["source_guard_v1", "local_recolor_v2"]
    batch.steps.insert(0, dict(domain="adjust", command="+monochrome", layer="Photo"))
    reply = batch.run()
    assert reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    details = reply["error"]["details"]
    assert details["completed"] == 0 and details["failed_step"] == 2
    assert not batch.doc.stack.done and not batch.attempts and not batch.source.projection_reads
    batch.steps[:] = [batch.steps[1]]
    assert batch.run()["ok"]


@pytest.mark.parametrize("hide_first", [False, True])
def test_export_checks_each_earlier_recolor_in_the_batch(batch, monkeypatch, hide_first):
    second = FakeNode("Second", uuid=new_uuid(), bounds=(2, 2, 1, 1), pixels=bytes([0, 0, 255, 255]))
    second.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(second, None)
    batch.steps.insert(1, dict(batch.steps[0], layer="Second"))
    call = batch.client.call

    def before_export(op, params=None):
        if op == "doc.export" and hide_first:
            batch.doc.rootNode().childNodes()[1].setVisible(False)
        return call(op, params)

    monkeypatch.setattr(batch.client, "call", before_export)
    reply = batch.run()
    if hide_first:
        assert not reply["ok"] and reply["error"]["details"]["failed_step"] == 4
        assert not batch.attempts and batch.dest.read_bytes() == b"old"
    else:
        assert reply["ok"] and reply["result"]["completed"] == 4
        assert len(batch.attempts) == 1 and batch.dest.read_bytes() == batch.written[-1]


@pytest.mark.parametrize("change", ["style", "pixels"])
def test_retry_rechecks_recolor_after_processing_events(batch, change):
    # Only a failed first export to a previously absent path is eligible to retry.
    batch.dest.unlink()
    original = batch.doc.exportImage

    def fail_first(path, info):
        if not batch.attempts:
            batch.attempts.append(path)
            return False
        return original(path, info)

    def events():
        if batch.attempts:
            _disturb(batch.doc, batch.source, change)

    batch.doc.exportImage = fail_first
    batch.ctx.process_events = events
    reply = batch.run()
    if change == "style":
        assert batch.source.layerStyleToAsl()
    else:
        assert batch.doc.rootNode().childNodes()[1].pixels == bytes(4)
    assert len(batch.attempts) == 1 and not batch.dest.exists()
    assert not reply["ok"] and not batch.doc.batchmode()
    assert reply["error"]["details"]["failed_step"] == 3


def test_removed_layer_during_active_node_change_does_not_report_success(tmp_path):
    application, doc, source = _document()
    data = tmp_path / "paint.bin"
    data.write_bytes(bytes([0, 255, 0, 255]))
    removed = []

    def remove(node):
        doc._active_node = node
        removed.append(node_uuid(node))
        node.remove()

    doc.setActiveNode = remove
    reply = _write(make_context(application), doc, "node.create", type="paintlayer", pixels={
        "x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
        "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
        "channel_order": "BGRA", "bytes_per_pixel": 4,
    })
    assert doc.rootNode().childNodes() == [source] and len(removed) == 1
    assert not reply["ok"]
    details = reply["error"]["details"]
    assert details["created_uuids"] == removed and details["outcome"] != "not_applied"
    assert details["undo_steps_unknown"]


@pytest.mark.parametrize("disturb", ["none", "foreign", "swapped", "disabled", "missing", "pixels", "extra"])
def test_nested_recolor_exports_only_with_its_verified_descendants(batch, disturb):
    # Each new patch becomes the following operation's source. Two earlier
    # results have valid masks at export, unlike a series on the same source.
    def change(layer, color, target, name):
        return dict(domain="adjust", command="+replace-color", layer=layer,
                    params=dict(source_color=color, target_color=target, name=name))

    batch.steps[:2] = [change("Photo", "#ff0000", "#00ff00", "Green"),
                       change("Green", "#00ff00", "#0000ff", "Blue"),
                       change("Blue", "#0000ff", "#ffaa00", "Orange")]
    call = batch.client.call

    def inject(op, params=None):
        if op == "doc.export":
            _, green, blue, orange = batch.doc.rootNode().childNodes()
            mask, = green.childNodes()
            if disturb == "foreign":
                green.addChildNode(FakeNode("Foreign", uuid=new_uuid()), None)
            elif disturb == "swapped":
                mask._uuid = new_uuid()
            elif disturb == "disabled":
                mask.setVisible(False)
            elif disturb == "missing":
                mask.remove()
            elif disturb == "pixels":
                green.pixels = bytes([255, 255, 0, 128])
            elif disturb == "extra":
                orange.addChildNode(FakeNode("Foreign", uuid=new_uuid()), None)
        return call(op, params)

    batch.client.call = inject
    reply = batch.run()
    if disturb == "none":
        assert reply["ok"] and reply["result"]["completed"] == 4
        assert batch.dest.read_bytes() == batch.written[-1]
    else:
        assert not reply["ok"] and reply["error"]["details"]["failed_step"] == 4
        assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"
        assert not batch.attempts and batch.dest.read_bytes() == b"old"
