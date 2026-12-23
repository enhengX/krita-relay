import json
from pathlib import Path
import pytest
from krita_relay import app
from socket_bridge import socket_bridge

FIXTURES = Path(__file__).parent / "fixtures"
LAYER_TREE = [
    {"uuid": "active", "name": "Active", "type": "paintlayer", "visible": True, "children": []},
    {"uuid": "target", "name": "Target", "type": "paintlayer", "visible": True, "children": [
        {"uuid": "local", "name": "Local selection", "type": "selectionmask", "visible": False, "children": []}]},
]
INFO = {"document_id": "doc-1", "selection": None, "active_layer": "active", "layers": LAYER_TREE}
STATE = {"document_id": "doc-1", "undo": {"available": True, "command": "Levels", "text": "Undo Levels"},
         "redo": {"available": False, "command": "", "text": "Redo "}}
STATUS = {"plugin_version": "0.1.0", "protocol_version": 1, "documents": [{"document_id": "doc-1", "name": "Sample"}]}


def peer(request, conn):
    op, params = request["op"], request["params"]
    if op == "hello":
        return {"protocol_version": 1, "plugin_version": "0.1.0"}
    if op == "status":
        return STATUS
    if op == "doc.info":
        return INFO
    if op == "undo.state":
        return STATE
    if op == "doc.render":
        Path(params["out_path"]).write_bytes(b"png")
        return {
            "document_id": "doc-1", "path": params["out_path"],
            "image_width": 299, "image_height": 167,
            "region": {"x": 17, "y": 23, "width": 1031, "height": 577},
            "scale": 299 / 1031, "scale_x": 299 / 1031, "scale_y": 167 / 577,
            "has_grid": params.get("grid", False),
            "selection_shown": False,
            "backdrop": params.get("backdrop", "transparent"),
            "layer": params.get("layer"),
        }
    if op == "doc.crop":
        return {"document_id": "doc-1", "undo_steps": 1, "undo_command": "Crop"}
    if op in ("undo.undo", "undo.redo"):
        return {"document_id": "doc-1", "performed": 1,
                "undo": {"available": False, "command": "", "text": "Undo "},
                "redo": {"available": True, "command": "Levels", "text": "Redo Levels"}}
    raise AssertionError(op)


@pytest.mark.parametrize("fixture", sorted(FIXTURES.rglob("*.json")), ids=lambda path: path.stem)
def test_actual_entrypoint_complete_envelope_fixtures(fixture, tmp_path, monkeypatch, capsys, assert_private):
    case = json.loads(fixture.read_text("utf-8"))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    with socket_bridge(tmp_path, peer) as (discovery, calls):
        code = app.main(case["argv"])
        output = json.loads(capsys.readouterr().out)
        output["request_id"] = "<request_id>"
        if output.get("ok") and isinstance(output.get("result"), dict) and "image_path" in output["result"]:
            path = Path(output["result"]["image_path"])
            assert path.is_file()
            assert_private(path, 0o600)
            assert path.parent == tmp_path / "cache" / "views"
            output["result"]["image_path"] = "<image_path>"
        if output.get("ok") and output.get("domain") == "canvas" and isinstance(output.get("result"), str):
            assert Path(output["result"]).is_file()
            output["result"] = "<image_path>"
        if output["command"] == "(parse-error)":
            # argparse quotes the list of valid choices on some Python versions.
            prefix, marker, choices = output["error"]["message"].partition("(choose from ")
            output["error"]["message"] = prefix + marker + choices.replace("'", "")
        assert code == case["exit_code"]
        assert output == case["envelope"]
        business = [request for request in calls if request["op"] != "hello"]
        assert [request["op"] for request in business] == case["ops"]
        if case.get("wire_params"):
            assert business[-1]["params"] == case["wire_params"]
