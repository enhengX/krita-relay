"""Bind the exact CLI output to the native patch before modifying a document."""
from pathlib import Path

import pytest

from krita_relay_bridge import protocol

from . import test_recolor_final_state

batch = test_recolor_final_state.batch


@pytest.mark.parametrize("command", ["+replace-color", "+recolor"])
@pytest.mark.parametrize("fault", ["color", "hole", "mask", "missing_digest", "bad_digest"])
def test_output_must_match_calculated_bytes_before_first_attachment(batch, command, fault):
    batch.steps[0]["command"] = command
    batch.source._bounds = (0, 0, 2, 1)
    batch.source.pixels = bytes([0, 0, 255, 128 if fault == "mask" else 255]) * 2
    call = batch.client.call
    reached = []

    def inject(op, params=None):
        if op == "node.create_patch":
            reached.append(op)
            payload = params["hide_mask"] if fault == "mask" else params["pixels"]
            file = Path(payload["path"])
            data = file.read_bytes()
            if fault == "missing_digest":
                del payload["sha256"]
            elif fault == "bad_digest":
                payload["sha256"] = ["invalid"]
            elif fault == "mask":
                file.write_bytes(data[:1] + bytes(1))
            else:
                file.write_bytes(data[:4] + (bytes(4) if fault == "hole" else bytes([255, 0, 0, 255])))
        return call(op, params)

    batch.client.call = inject
    reply = batch.run()
    assert reached == ["node.create_patch"]
    assert not reply["ok"] and reply["error"]["details"]["failed_step"] == 1
    assert reply["error"]["details"]["failed_effect"]["outcome"] == "not_applied"
    assert not batch.doc.stack.done and not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.rootNode().childNodes() == [batch.source] and not batch.source.childNodes()


def test_old_bridge_without_output_verification_stops_before_first_write(batch):
    batch.client.plugin_info["features"] = ["source_guard_v1", "local_recolor_v1", "recolor_export_v1"]
    batch.steps.insert(0, dict(domain="adjust", command="+monochrome", layer="Photo"))
    reply = batch.run()
    assert reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    assert reply["error"]["details"]["completed"] == 0
    assert not batch.doc.stack.done and not batch.attempts and not batch.source.projection_reads


@pytest.mark.parametrize("alpha", [128, 255])
@pytest.mark.parametrize("export", [True, False])
def test_verified_output_digest_is_reused_only_until_live_export(batch, monkeypatch, alpha, export):
    from hashlib import sha256

    from krita_relay_bridge.ops import recolor, source_guard

    batch.source.pixels = bytes([0, 0, 255, alpha])
    green = bytes([0, 255, 0, alpha])
    if not export:
        batch.steps.pop()
    checks = []
    stage = []

    def measure(data):
        if bytes(data) == green:
            checks.append(stage[-1])
        return sha256(data)

    def record(op):
        handler = batch.client._dispatcher._ops[op]

        def wrapped(params, **kwargs):
            stage.append(op)
            try:
                return handler(params, **kwargs)
            finally:
                stage.pop()

        monkeypatch.setitem(batch.client._dispatcher._ops, op, wrapped)

    record("node.create_patch")
    record("doc.export")
    monkeypatch.setattr(recolor, "sha256", measure)
    monkeypatch.setattr(source_guard, "sha256", measure)
    reply = batch.run()
    assert reply["ok"]
    assert checks == (["node.create_patch", "doc.export"] if export else ["node.create_patch"])
    assert len(batch.attempts) == int(export)
    if export:
        assert batch.dest.read_bytes() == batch.written[-1]


@pytest.mark.parametrize("field", ["digest", "with_export_check"])
@pytest.mark.parametrize("alpha", [128, 255])
def test_late_request_mutation_cannot_change_verified_export_evidence(batch, monkeypatch, field, alpha):
    batch.source.pixels = bytes([0, 0, 255, alpha])
    ops = batch.client._dispatcher._ops
    create = ops["node.create_patch"]
    requests, changed = [], []

    def intercept(params, **kwargs):
        requests.append(params)
        return create(params, **kwargs)

    def events():
        if requests and not changed and len(batch.doc.rootNode().childNodes()) == 2:
            request = requests[0]
            assert request["with_export_check"] is True
            if field == "digest":
                request["pixels"]["sha256"] = "0" * 64
            else:
                request["with_export_check"] = False
            changed.append(field)

    monkeypatch.setitem(ops, "node.create_patch", intercept)
    batch.ctx.process_events = events
    reply = batch.run()
    assert changed == [field]
    assert reply["ok"] and len(batch.attempts) == 1 and batch.dest.read_bytes() == batch.written[-1]
