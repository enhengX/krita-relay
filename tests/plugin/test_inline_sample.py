"""The single-pixel wire shortcut must match the original native file exchange."""
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from krita_relay import canvas
from krita_relay.contract.wire import protocol
from krita_relay.imaging import colors, pixels
from krita_relay_bridge import protocol as remote

from .fakes import SRGB, FakeDocument, FakeNode, make_ops, single_document


POINT = dict(x=3, y=4, width=1, height=1)


def ops_for(data, depth="U8"):
    color = (SRGB[0], depth, SRGB[2])
    layer = FakeNode("Photo", bounds=(3, 4, 1, 1), color=color, pixels=data)
    doc = FakeDocument(width=8, height=8, layers=[layer], active_node=layer, color=color)
    return make_ops(single_document(doc))


def sample(bridge):
    return canvas.execute("+sample-color", dict(x=3, y=4, coord_space="doc"), bridge=bridge,
                          target={"document_id": None}, layer="Photo", deadline_mono=protocol.monotonic() + 20)


@pytest.mark.parametrize("depth,data,color,rgba", [
    ("U8", bytes((51, 34, 17, 0)), "#112233", [17, 34, 51, 0]),
    ("U16", struct.pack("<4H", 65535, 129, 128, 32768), "#0001FF", [128, 129, 65535, 32768]),
])
def test_inline_and_legacy_sample_have_identical_output(depth, data, color, rgba, monkeypatch, tmp_path):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    ops = ops_for(data, depth)
    hello = ops["hello"]({"protocol_version": protocol.PROTOCOL_VERSION})
    assert "inline_sample_v1" in hello["features"]
    calls = []

    def call(op, params):
        calls.append((op, params))
        return ops[op](params)

    bridge = SimpleNamespace(handshake=lambda: {}, call=call)
    legacy = sample(bridge)
    assert "out_path" in calls[-1][1] and not list(tmp_path.rglob("*.bin"))
    bridge.handshake = lambda: hello
    monkeypatch.setattr(canvas, "pixel_exchange", lambda: pytest.fail("inline sample touched the pixel cache"))
    assert sample(bridge) == legacy
    assert legacy["rgba"] == rgba and legacy["color"] == color
    assert calls[-1] == ("node.read_pixels", dict(document_id=None, layer="Photo", region=POINT, inline_sample=True))


@pytest.mark.parametrize("options", [
    dict(region=None), dict(region=dict(POINT, width=2)), dict(region=dict(POINT, height=True)),
    dict(inline_sample="yes"), dict(out_path="ignored"), dict(selection_path="ignored"),
    dict(guard_source=True), dict(crop_to_selection=True),
])
def test_bridge_only_inlines_an_explicit_unguarded_point(options):
    read = ops_for(bytes(4))["node.read_pixels"]
    with pytest.raises(remote.OpError) as err:
        read(dict(inline_sample=True, region=POINT) | options)
    assert err.value.code == remote.INVALID_PARAMS


def test_inline_sample_rejects_float_data():
    read = ops_for(bytes(8), "F16")["node.read_pixels"]
    with pytest.raises(remote.OpError) as err:
        read(dict(inline_sample=True, region=POINT))
    assert err.value.code == remote.UNSUPPORTED_OPERATION


@pytest.mark.parametrize("bad", [
    dict(channel_order="RGBA"), dict(color_depth="F16"), dict(sample_hex="00"),
    dict(sample_hex="zzzzzzzz"), dict(sample_hex="00 00 00"), dict(sample_hex=None),
    dict(x=2), dict(height=True), dict(bytes_per_pixel=8), dict(bytes_per_pixel=4.0), dict(color_model="CMYK"),
])
def test_malformed_sample_fails_without_retrying(bad):
    read = ops_for(bytes(4))["node.read_pixels"]
    calls = []

    def call(op, params):
        calls.append(op)
        return read(params) | bad

    bridge = SimpleNamespace(handshake=lambda: {"features": ["inline_sample_v1"]}, call=call)
    with pytest.raises(protocol.OpError) as err:
        sample(bridge)
    assert err.value.code == protocol.PROTOCOL_MISMATCH and calls == ["node.read_pixels"]


def test_u16_sample_rounding_for_every_native_value():
    codes = np.arange(65536, dtype=np.uint16)
    bgra = np.repeat(codes[:, None, None], 4, axis=2)
    ref = pixels.to_rgba(bgra, {"color_depth": "U16"})
    expected = colors._rgb8(ref)[:, 0, 0]
    meta = dict(POINT, channel_order="BGRA", color_depth="U16", color_model="RGBA",
                color_profile=SRGB[2], bytes_per_pixel=8, document_id="d", uuid="layer")
    for code, result in enumerate(expected.tolist()):
        meta["sample_hex"] = struct.pack("<H", code).hex() * 4
        value = canvas._sample(meta, POINT)
        assert value["rgba"] == [code] * 4 and value["color"] == "#" + f"{result:02X}" * 3


@pytest.mark.parametrize("document,layer,identity,valid", [
    ("doc-" + "a" * 32 + "-1", "Photo", {"document_id": "doc-" + "b" * 32 + "-2"}, False),
    (None, "Photo", {"document_id": ""}, False),
    (None, "Photo", {"name": "Other"}, False),
    (None, None, {"name": "Photo"}, False),
    (None, "Photo", {"uuid": ""}, False),
    (None, "{00000000-0000-0000-0000-000000000004}", {"uuid": "00000000-0000-0000-0000-000000000004"}, True),
    ("art.kra", "00000000-0000-0000-0000-000000000003", {"name": "00000000-0000-0000-0000-000000000003"}, True),
])
def test_inline_uses_bound_document_and_allows_uuid_shaped_layer_names(document, layer, identity, valid):
    meta = ops_for(bytes(4))["node.read_pixels"](dict(inline_sample=True, region=POINT))
    bridge = SimpleNamespace(handshake=lambda: {"features": ["inline_sample_v1"]}, call=lambda *args: meta | identity)

    def run():
        return canvas.execute("+sample-color", dict(x=3, y=4, coord_space="doc"), bridge=bridge,
                              target={"document_id": document}, layer=layer, deadline_mono=protocol.monotonic() + 20)

    if valid:
        assert run()["layer"] == identity.get("uuid", meta["uuid"])
    else:
        with pytest.raises(protocol.OpError) as err:
            run()
        assert err.value.code == protocol.PROTOCOL_MISMATCH
