"""The pixel cache must never replace evidence from a completed wire call."""
from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from krita_relay import app, kernel, paths
from krita_relay.contract.wire import protocol


def _import_with_cleanup(tmp_path, monkeypatch, capsys, outcome, *, batch, blocked):
    doc = "doc-" + "b" * 32 + "-1"
    uid = "00000000-0000-0000-0000-0000000000aa"
    source = tmp_path / "pixel.png"
    ok, data = cv2.imencode(".png", np.zeros((1, 1, 3), np.uint8))
    assert ok
    source.write_bytes(data.tobytes())
    cleanup, calls = [], []
    bridge = SimpleNamespace(last_write=None)
    proof = dict(document_id=doc, created_uuids=[] if outcome == "unknown" else [uid],
                 outcome=outcome, last_action_unknown=outcome == "unknown",
                 confirmed_undo_steps=int(outcome != "unknown"), undo_steps_unknown=outcome == "unknown",
                 phase="response" if outcome == "unknown" else "lower_layer", business_sent=True)

    def call(op, params):
        calls.append(op)
        if op == "doc.info":
            return dict(document_id=doc, color_model="RGBA", color_depth="U8", color_profile="sRGB-elle-V2-srgbtrc.icc")
        assert op == "node.create" and Path(params["pixels"]["path"]).stat().st_size == 4
        proof["op_id"] = f"{bridge.request_id}:{len(calls) + 1}"
        if outcome == "applied":
            bridge.last_write = {**proof, "phase": "finish"}
            return dict(document_id=doc, uuid=uid, undo_steps=1)
        error = protocol.OpError(protocol.TIMEOUT, "Write deadline expired")
        error.details = dict(proof)
        raise error

    def connect(request_id, deadline_mono):
        bridge.request_id = request_id
        return nullcontext(bridge)

    def remove(directory):
        cleanup.append(directory)
        if blocked:
            raise PermissionError("private cleanup path")
        original(directory)

    bridge.call = call
    monkeypatch.setattr(kernel, "OpsClient", connect)
    original = paths.shutil.rmtree
    monkeypatch.setattr(paths, "shutil", SimpleNamespace(rmtree=remove))
    params = {"path": str(source), "position": "bottom"}
    steps = [{"domain": "layer", "command": "+import", "params": params},
             {"domain": "adjust", "command": "+monochrome"}]
    args = (["batch", "--steps", json.dumps(steps)] if batch else
            ["layer", "+import", "--path", str(source), "--position", "bottom"])
    assert app.main(args) == 1
    response = json.loads(capsys.readouterr().out)
    assert len(cleanup) == 1 and cleanup[0].exists() is blocked
    assert calls == ["doc.info"] * (2 if batch else 1) + ["node.create"]
    assert proof["op_id"].startswith(response["request_id"] + ":")
    return response["error"], proof


@pytest.mark.parametrize("outcome", ["partial", "unknown"])
def test_normal_cleanup_preserves_original_error(runtime_env, tmp_path, monkeypatch, capsys, outcome):
    error, proof = _import_with_cleanup(tmp_path, monkeypatch, capsys, outcome, batch=False, blocked=False)
    assert error["code"] == protocol.TIMEOUT and error["details"] == proof


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("outcome", ["partial", "unknown", "applied"])
def test_blocked_cleanup_preserves_write_evidence(runtime_env, tmp_path, monkeypatch, capsys, outcome, batch):
    error, proof = _import_with_cleanup(tmp_path, monkeypatch, capsys, outcome, batch=batch, blocked=True)
    details = error.get("details", {})
    effect = details.get("failed_effect", {}) if batch else details
    assert effect.get("outcome") == outcome
    if outcome == "applied":
        proof["phase"] = "cleanup"
    assert effect == proof and "private cleanup path" not in str(error)
    assert error["code"] == (protocol.OPERATION_FAILED if outcome == "applied" else protocol.TIMEOUT)
    if batch:
        assert details["completed"] == details["undo_steps"] == 0 and details["results"] == []
        assert details["confirmed_undo_steps"] == proof["confirmed_undo_steps"]
        assert details["undo_steps_unknown"] == proof["undo_steps_unknown"]
