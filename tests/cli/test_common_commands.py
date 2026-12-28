"""Compare common CLI requests against full parsing and Pydantic validation."""
import json

import pytest

from krita_relay import app


pytestmark = pytest.mark.usefixtures("runtime_env")


def _compare(capsys, monkeypatch, args, ok):
    argv = ["--dry-run", *args] if args[0].startswith("--") else [*args, "--dry-run"]

    def invoke():
        assert app.main(argv.copy()) == int(not ok)
        output = capsys.readouterr()
        assert not output.err
        reply = json.loads(output.out)
        assert reply.pop("request_id") and reply["ok"] is ok
        if not ok:
            assert reply["error"]["code"] == "INVALID_PARAMS"
        # Keep distinctions such as 0 vs 0.0 vs -0.0 vs false.
        return json.dumps(reply, sort_keys=True, allow_nan=False)

    actual = invoke()
    with monkeypatch.context() as patch:
        patch.setattr(app, "_common_request", lambda raw: None)
        assert actual == invoke()


@pytest.mark.parametrize("args,ok", [
    (["status"], True),
    (["status", "--doc"], True),
    (["--doc", "status", "--layer", "undo", "--jq", ".request"], True),
    (["--doc", "status", "status", "--layer=--dry-run"], True),
    (["status", "--doc=canvas", "--timeout", "30", "--jq=."], True),
    (["status", "--doc", "\ud800"], False),
    (["--layer", "\u3000", "status"], False),
    (["status", "--timeout", "--layer", "Photo"], False),
    (["--timeout=NaN", "status"], False),
    (["status", "--timeout", "0"], False),
    (["status", "--jq", ".request[0]"], False),
    (["status", "--unknown"], False),
    (["file", "+export", "--path", "relative.png"], False),
    (["canvas", "+sample-color", "--x", "0", "--y", "4095"], True),
    (["--doc", "file", "canvas", "+sample-color", "--y=1e3", "--layer", "Photo", "--x=-0.0"], True),
    (["canvas", "+sample-color", "--x", "0.25", "--y", "1", "--coord-space", "norm1000"], True),
    (["canvas", "+sample-color", "--x", "0.25", "--y", "1"], False),
    (["canvas", "+sample-color", "--x", "1e309", "--y", "0"], False),
    (["canvas", "+sample-color", "--x", "1", "--y", "0", "--doc"], False),
    (["batch", "--steps", "[]"], False),
    (["batch", "--steps", "[{"], False),
])
def test_common_arguments_match_full_validation(capsys, monkeypatch, args, ok):
    _compare(capsys, monkeypatch, args, ok)


@pytest.mark.parametrize("name,flags,ok", [
    ("a.png", [], True),
    ("a b.PNG", ["--overwrite", "--fast-png", "--doc=canvas"], True),
    ("a.JPEG", ["--no-overwrite", "--no-fast-png"], True),
    ("a.jpg", ["--fast-png"], False),
    ("a.png", ["--layer", "Photo"], False),
    ("a.png", ["--fast-png=false"], False),
    ("a\0b.png", [], False),
])
def test_export_matches_full_validation(tmp_path, capsys, monkeypatch, name, flags, ok):
    _compare(capsys, monkeypatch, ["file", "+export", "--path", str(tmp_path / name), *flags], ok)


@pytest.mark.parametrize("second,ok", [
    ({"layer": "Photo", "params": {"x": -1, "y": 4096}}, True),
    ({"layer": None, "params": {"x": 2**53 + 1, "y": -0.0, "coord_space": "doc"}}, True),
    ({"params": {"x": True, "y": 0}}, False),
    ({"params": {"x": float("nan"), "y": 0}}, False),
    ({"params": {"x": 10**400, "y": 0}}, False),
    ({"params": {"x": 1, "y": 0, "extra": None}}, False),
    ({"command": "+unknown"}, False),
    ({"extra": False}, False),
    ({"layer": "\ud800"}, False),
])
def test_sample_batch_matches_full_validation(capsys, monkeypatch, second, ok):
    step = dict(domain="canvas", command="+sample-color", params={"x": 0, "y": 1})
    steps = json.dumps([step, {**step, **second}])
    _compare(capsys, monkeypatch, ["--doc=Photo", "batch", "--steps", steps], ok)


@pytest.mark.parametrize("name", ["..png", "...png", "result.png/", "result.png/.", "result.jpg/"])
def test_export_uses_original_path_without_normalizing_it(tmp_path, capsys, monkeypatch, name):
    path = str(tmp_path) + "/" + name
    _compare(capsys, monkeypatch, ["file", "+export", "--path", path, "--overwrite"], False)


@pytest.mark.parametrize("steps,ok", [("-1", False), ("0", False), ("1", True), ("50", True), ("51", False)])
def test_undo_limit_matches_full_validation(capsys, monkeypatch, steps, ok):
    _compare(capsys, monkeypatch, ["undo", "+redo", "--steps", steps], ok)
