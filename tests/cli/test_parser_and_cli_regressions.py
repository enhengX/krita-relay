import json

import pytest

from krita_relay import app, installer, kernel

pytestmark = pytest.mark.usefixtures("runtime_env")


@pytest.mark.parametrize("argv", [
    ["canvas", "+view", "--unknown"],
    ["undo", "+undo", "--steps", "not-a-number"],
    ["adjust", "+monochrome", "--name"],
])
def test_parser_failures_use_frozen_parse_error_identity(argv, capsys):
    assert app.main(argv) == 1
    response = json.loads(capsys.readouterr().out)
    assert (response["domain"], response["command"]) == ("cli", "(parse-error)")
    assert response["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("target", [("geometry", "+missing"), ("unknown", "+view")])
def test_schema_inspect_rejects_unmounted_target_before_dry_run(target, dry_run, capsys):
    argv = ["schema", *target, *(["--dry-run"] if dry_run else [])]
    assert app.main(argv) == 1
    response = json.loads(capsys.readouterr().out)
    assert (response["domain"], response["command"]) == ("schema", "inspect")
    assert response["error"]["code"] == "UNSUPPORTED_OPERATION"


@pytest.mark.parametrize("name", ["canvas", "undo", "status"])
@pytest.mark.parametrize("before", [False, True])
def test_command_words_are_valid_document_names(name, before, monkeypatch, capsys):
    def execute(*args, **kwargs):
        assert kwargs["options"]["doc"] == name
        return {}

    monkeypatch.setattr(kernel, "execute", execute)
    argv = ["--doc", name, "status"] if before else ["status", "--doc", name]
    assert app.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


@pytest.mark.parametrize("argv,expected", [
    (["status", "--doc"], {"undo": {"count": 0}}),
    (["--doc", "status"], {"undo": {"count": 0}}),
    (["--doc", "status", "--layer", "undo", "--jq", ".undo"], {"count": 0}),
])
def test_status_accepts_bare_document_observation_flag(argv, expected, monkeypatch, capsys):
    def execute(*args, **kwargs):
        assert kwargs["options"]["doc"] is None
        assert kwargs["options"]["doc_info"] is True
        return {"undo": {"count": 0}}

    monkeypatch.setattr(kernel, "execute", execute)
    assert app.main(argv) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["ok"] is True
    assert response["result"] == expected


@pytest.mark.parametrize("argv", [
    ["undo", "+undo", "--layer", "--dry-run"],
    ["undo", "+redo", "--jq", "--dry-run", "--jq", "."],
    ["--timeout", "--dry-run", "--timeout", "3", "undo", "+undo"],
    ["layer", "+fill", "--color", "#AABBCC", "--jq", "--dry-run", "--jq", "."],
    ["layer", "+fill", "--color", "#AABBCC", "--timeout", "--dry-run", "--timeout", "3"],
    ["bridge", "install", "--layer", "--dry-run"],
    ["skill", "install", "--layer", "--dry-run"],
    ["status", "--layer", "--doc"],
    ["status", "--layer"],
])
def test_missing_global_value_never_dispatches(argv, capsys, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("dispatched malformed arguments")

    monkeypatch.setattr(kernel, "execute", unexpected)
    monkeypatch.setattr(installer, "install_bridge", unexpected)
    monkeypatch.setattr(installer, "install_skill", unexpected)
    assert app.main(argv) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_PARAMS"


def test_explicit_layer_name_can_look_like_a_flag():
    args, options = app._extract_globals(["status", "--layer", "old", "--layer=--dry-run"])
    assert args == ["status"]
    assert options == {"layer": "--dry-run"}
