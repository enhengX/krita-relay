"""Exercise the installed console entry across separate command processes."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading

import pytest

from krita_relay.contract.wire import protocol


ROOT = Path(__file__).resolve().parents[2]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)


@pytest.fixture
def integration_bridge():
    temporary = tempfile.TemporaryDirectory(prefix="krita-relay-it-", dir="/tmp")
    tmp_path = Path(temporary.name)
    config = tmp_path / "config"
    cache = tmp_path / "cache"
    config.mkdir(mode=0o700)
    for directory in (cache, cache / "views", cache / "pixels", cache / "run"):
        directory.mkdir(mode=0o700)
    state = {"width": 19, "height": 11, "history": [], "calls": [], "selection": None}
    state["layers"] = [
        {"uuid": "active", "name": "Active paint", "type": "paintlayer", "visible": True, "children": []},
        {"uuid": "target", "name": "Masked target", "type": "paintlayer", "visible": True,
         "children": [{"uuid": "local", "name": "Local selection", "type": "selectionmask",
                       "visible": True, "children": []}]},
    ]

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            connection = object()
            for line in self.rfile:
                message = protocol.decode(line)
                state["calls"].append({**message, "_connection": connection})
                params, op = message["params"], message["op"]
                result = {}
                if op == "hello":
                    result = {"protocol_version": 1, "plugin_version": "0.1.0"}
                elif op == "status":
                    result = {"protocol_version": 1, "plugin_version": "0.1.0", "documents": [
                        {"document_id": "doc-integration", "name": "CLI integration", "width": state["width"], "height": state["height"]}]}
                elif op == "doc.info":
                    result = {"document_id": "doc-integration", "width": state["width"], "height": state["height"],
                              "selection": state["selection"], "active_layer": "active", "layers": state["layers"]}
                elif op == "doc.open":
                    result = {"document_id": "new-doc", "undo_steps": 0}
                elif op == "undo.state":
                    result = {"document_id": "doc-integration", "undo": {
                        "available": bool(state["history"]), "command": "Edit" if state["history"] else "",
                        "text": "Undo Edit" if state["history"] else "Undo "},
                        "redo": {"available": False, "command": "", "text": "Redo "}}
                elif op == "doc.render":
                    Path(params["out_path"]).write_bytes(PNG)
                    region = params.get("region") or {"x": 0, "y": 0, "width": state["width"], "height": state["height"]}
                    result = {"document_id": "doc-integration", "path": params["out_path"], "image_width": 1,
                              "image_height": 1, "region": region, "scale": 1 / region["width"],
                              "scale_x": 1 / region["width"], "scale_y": 1 / region["height"],
                              "has_grid": params.get("grid", False), "selection_shown": False,
                              "backdrop": params.get("backdrop", "transparent"), "layer": params.get("layer")}
                elif op == "doc.export":
                    result = {"document_id": params["document_id"], "path": params["path"],
                              "undo_steps": 0, "undo_command": None}
                elif op in {"filter.create_mask", "doc.crop"}:
                    state["history"].append((state["width"], state["height"]))
                    if op == "doc.crop":
                        state["width"], state["height"] = params["width"], params["height"]
                    result = {"document_id": "doc-integration", "undo_steps": 1, "undo_command": "Edit"}
                elif op == "undo.undo":
                    performed = 0
                    while state["history"] and performed < params["steps"]:
                        state["width"], state["height"] = state["history"].pop()
                        performed += 1
                    result = {"document_id": "doc-integration", "performed": performed,
                              "undo": {"available": bool(state["history"]),
                                       "command": "Edit" if state["history"] else "", "text": "Undo "},
                              "redo": {"available": bool(performed), "command": "Edit" if performed else "", "text": "Redo "}}
                self.wfile.write(protocol.encode(protocol.success(message["id"], result)))
                self.wfile.flush()

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    address = str(tmp_path / "bridge.sock")
    server = Server(address, Handler)
    Path(address).chmod(0o600)
    discovery = config / "bridge.json"
    discovery.write_text(json.dumps({"address": address, "pid": os.getpid(),
                                     "plugin_version": "0.1.0", "protocol_version": 1}))
    discovery.chmod(0o600)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = {**os.environ, "HOME": str(tmp_path), "KRITA_RELAY_CONFIG_DIR": str(config),
           "KRITA_RELAY_CACHE_DIR": str(cache),
           "PYTHONPATH": os.pathsep.join((str(ROOT / "cli/src"), str(ROOT)))}

    def run(*args, ok=True):
        process = subprocess.run([sys.executable, "-m", "krita_relay", *args], env=env,
                                 cwd=tmp_path, capture_output=True, text=True, timeout=15)
        data = json.loads(process.stdout)
        assert set(data) == {"ok", "domain", "command", "request_id", "result" if ok else "error"}, process.stdout
        assert data["ok"] is ok, process.stdout + process.stderr
        assert (process.returncode == 0) is ok, process.stderr
        return data

    try:
        yield state, run, config, cache
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        temporary.cleanup()


@pytest.mark.parametrize("opening", [False, True])
def test_batch_keeps_one_document_connection_and_deadline(integration_bridge, opening):
    state, run, config, _ = integration_bridge
    steps = [
        {"domain": "adjust", "command": "+monochrome", "layer": "Photo"},
        {"domain": "file", "command": "+export", "params": {"path": str(config.parent / "out.png")}},
    ]
    if opening:
        steps.insert(0, {"domain": "file", "command": "+open", "params": {"path": "/tmp/in.png"}})
    result = run("batch", "--steps", json.dumps(steps))["result"]
    calls = state["calls"]
    assert [c["op"] for c in calls] == ["hello", "doc.open" if opening else "doc.info", "filter.create_mask", "doc.export"]
    assert len({c["_connection"] for c in calls}) == len({c["deadline_mono"] for c in calls}) == 1
    doc = "new-doc" if opening else "doc-integration"
    assert result["document_id"] == doc and result["completed"] == len(steps)
    assert calls[-2]["params"]["layer"] == "Photo" and result["undo_steps"] == 1
    assert all(c["params"]["document_id"] == doc for c in calls[-2:])


def test_batch_checks_every_step_before_connecting(integration_bridge):
    state, run, _, _ = integration_bridge
    first = {"domain": "adjust", "command": "+monochrome"}
    for second in (
        {"domain": "adjust", "command": "+unknown"},
        {"domain": "adjust", "command": "+monochrome", "layer": ""},
        {"domain": "adjust", "command": "+replace-color", "params": {"source_color": "#ff0000"}},
        {"domain": "file", "command": "+open", "params": {"path": "/tmp/in.png"}},
        {"domain": "geometry", "command": "+scale", "params": {"width": 12}, "layer": "Photo"},
    ):
        error = run("batch", "--steps", json.dumps([first, second]), ok=False)["error"]
        assert error["code"] == "INVALID_PARAMS"
    assert not state["calls"]


def test_cli_forwards_export_overwrite_permission(integration_bridge):
    state, run, config, _ = integration_bridge
    path = str(config.parent / "out.png")
    for flags in ((), ("--overwrite",), ("--no-overwrite",)):
        run("file", "+export", "--doc", "doc-integration", "--path", path, *flags)
    exports = [call["params"] for call in state["calls"] if call["op"] == "doc.export"]
    assert exports == [
        {"document_id": "doc-integration", "path": path, "overwrite": False},
        {"document_id": "doc-integration", "path": path, "overwrite": True},
        {"document_id": "doc-integration", "path": path, "overwrite": False},
    ]


def test_separate_cli_processes_observe_edit_crop_and_undo(integration_bridge):
    state, run, config, cache = integration_bridge
    assert run("doctor")["ok"]
    view = run("canvas", "+view")["result"]
    image = Path(view["image_path"])
    assert image.parent == cache / "views"
    assert image.read_bytes() == PNG
    assert image.stat().st_mode & 0o777 == 0o600
    assert view == {"document_id": "doc-integration", "image_path": str(image), "width": 1, "height": 1,
                    "region": {"x": 0, "y": 0, "width": 19, "height": 11}, "scale": 1 / 19,
                    "scale_x": 1 / 19, "scale_y": 1 / 11, "has_grid": False,
                    "selection_shown": False, "backdrop": "transparent", "layer": None}
    observed = run("status", "--doc", "doc-integration")["result"]
    assert observed["document"]["selection"] is None
    assert observed["document"]["active_layer"] == "active"
    assert observed["document"]["layers"][1]["children"][0]["type"] == "selectionmask"
    assert "undo" in observed
    edited = run("adjust", "+monochrome", "--doc", "doc-integration", "--layer", "active")["result"]
    assert edited["undo_steps"] == 1 and "performed" not in edited
    adjusted = next(message for message in state["calls"] if message["op"] == "filter.create_mask")
    assert adjusted["params"] == {"document_id": "doc-integration", "layer": "active",
                                  "name": "Monochrome", "use_selection": True}
    assert run("undo", "+undo", "--doc", "doc-integration")["result"]["performed"] == 1
    crop = run("geometry", "+crop", "--x", "1", "--y", "2", "--width", "10", "--height", "7",
               "--doc", "doc-integration")["result"]
    assert crop["undo_steps"] == 1 and "performed" not in crop
    assert (state["width"], state["height"]) == (10, 7)
    run("status", "--doc", "doc-integration")
    undo = run("undo", "+undo", "--doc", "doc-integration", "--steps", "5")["result"]
    assert undo["performed"] == 1 and "undo_steps" not in undo
    assert (state["width"], state["height"]) == (19, 11)
    assert run("canvas", "+view", "--doc", "doc-integration", "--jq", ".image_path")["result"]
    assert image.exists()
    assert all(isinstance(message["deadline_mono"], (int, float)) for message in state["calls"])
    for message in state["calls"]:
        if message["op"] != "hello":
            greeting = next(call for call in state["calls"] if call["op"] == "hello" and
                            call["_connection"] is message["_connection"])
            assert greeting["deadline_mono"] == message["deadline_mono"]


def test_rejected_inputs_and_management_dry_runs_have_zero_bridge_io(integration_bridge):
    state, run, config, cache = integration_bridge
    for args in (("layer", "+list"), ("raw",),
                 ("canvas", "+view", "--jq", ".image_path | ."),
                 ("adjust", "+monochrome", "--name", " "),
                 ("geometry", "+crop", "--width", "0")):
        assert run(*args, ok=False)["error"]["code"] == "INVALID_PARAMS"
    for args in (("doctor",), ("bridge", "install"), ("skill", "install"),
                 ("canvas", "+view"), ("adjust", "+monochrome")):
        response = run(*args, "--dry-run")
        assert response["result"]["dry_run"] is True
    assert not state["calls"]
    assert not list((cache / "views").iterdir())


def test_status_preserves_global_selection_with_independent_local_target(integration_bridge):
    state, run, _, _ = integration_bridge
    state["selection"] = {"x": 2, "y": 3, "width": 4, "height": 5}
    document = run("status", "--doc", "doc-integration", "--layer", "target")["result"]["document"]
    assert document["selection"] == state["selection"]
    assert document["active_layer"] != "target"
    assert document["layers"][1]["uuid"] == "target"
    assert document["layers"][1]["children"][0]["type"] == "selectionmask"
