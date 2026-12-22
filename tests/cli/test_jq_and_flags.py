import json
import pytest
from krita_relay import app, kernel
from krita_relay.contract.wire.protocol import OpError


@pytest.mark.parametrize("expression", [".x | .y", "image_path", ".a[0]", "..x", ""])
def test_invalid_jq_fails_before_dispatch(expression, capsys, monkeypatch):
    monkeypatch.setattr(kernel, "execute", lambda *a, **k: pytest.fail("dispatched"))
    assert app.main(["canvas", "+view", "--jq", expression]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("args", [
    ["--doc", "d1", "--timeout", "5", "--jq", ".image_path", "canvas", "+view"],
    ["canvas", "+view", "--doc", "d1", "--timeout", "5", "--jq", ".image_path"],
])
def test_global_flags_before_or_after_command(args, capsys, monkeypatch):
    def execute(*a, **kwargs):
        assert kwargs["options"]["doc"] == "d1"
        assert kwargs["deadline_mono"] > 0
        return {"image_path": "/cache/view.png"}
    monkeypatch.setattr(kernel, "execute", execute)
    assert app.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["result"] == "/cache/view.png"
    assert output["domain"] == "canvas" and output["command"] == "+view"


@pytest.mark.parametrize("option", [["--dry-r"], ["--do", "target"], ["--time", "5"]])
@pytest.mark.parametrize("before", [True, False])
def test_abbreviated_options_are_rejected_before_dispatch(option, before, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(kernel, "execute", lambda *args, **kwargs: pytest.fail("dispatched"))
    command = ["file", "+export", "--path", str(tmp_path / "out.png")]
    assert app.main(option + command if before else command + option) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("before", [True, False])
def test_export_dry_run_flag_is_local_in_both_positions(before, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(kernel, "execute", lambda *args, **kwargs: pytest.fail("dispatched"))
    command = ["file", "+export", "--path", str(tmp_path / "out.png")]
    assert app.main(["--dry-run", *command] if before else [*command, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["dry_run"] is True


def test_error_ignores_valid_jq(capsys, monkeypatch):
    def execute(*a, **k):
        raise OpError("NO_DOCUMENT", "No active document")
    monkeypatch.setattr(kernel, "execute", execute)
    assert app.main(["canvas", "+view", "--jq", ".image_path"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == {"code": "NO_DOCUMENT", "message": "No active document"}


@pytest.mark.parametrize("argv", [["bridge", "install"], ["skill", "install"], ["doctor"], ["status"], ["schema"]])
def test_dry_run_all_commands_is_local(argv, capsys, monkeypatch):
    monkeypatch.setattr(kernel, "execute", lambda *a, **k: pytest.fail("dispatch"))
    assert app.main(argv + ["--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["dry_run"] is True
