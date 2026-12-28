"""Common requests should need only the standard library before dispatch."""
import json
from pathlib import Path
import subprocess
import sys

import krita_relay
from krita_relay import app
from krita_relay.contract.registry.catalog import mounted
from krita_relay.contract.wire import protocol


def test_common_requests_without_models(runtime_env):
    root = Path(krita_relay.__file__).resolve().parents[1]
    code = """
import contextlib, io, json, sys
sys.path.insert(0, sys.argv[1])
from krita_relay import app
steps = [dict(domain="canvas", command="+sample-color", layer="Photo", params=dict(x=3, y=4))] * 4
for args in (["status", "--doc"], ["status", "--doc", "Image", "--jq", "."],
             ["canvas", "+sample-color", "--x", "3", "--y", "4", "--layer", "Photo"],
             ["file", "+export", "--path", sys.argv[2], "--fast-png"],
             ["batch", "--steps", json.dumps(steps), "--doc", "Image"],
             ["undo", "+undo", "--steps", "2"]):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert app.main([*args, "--dry-run"]) == 0, args
        assert json.loads(out.getvalue())["result"]["dry_run"]
from krita_relay import kernel
for name in ("krita_relay.contract.registry.models", "krita_relay.imaging.coords",
             "krita_relay.config", "krita_relay.validation", "pydantic", "numpy", "cv2"):
    assert name not in sys.modules, name
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, str(root),
                    str(protocol.config_dir() / "image.png")], check=True)


def test_common_option_types_and_defaults_match_models(runtime_env):
    from krita_relay.common_params import FIELDS
    from krita_relay.config import Config

    assert app.load_config() == Config().model_dump()
    for name, fields in FIELDS.items():
        model = next(item.model for item in mounted() if item.model_name == name)
        assert fields == app._parser_fields(model)


def test_common_commands_observe_config_changes_and_errors(runtime_env, capsys):
    path = protocol.config_dir() / "config.toml"
    original = app.load_config()
    original["request"]["default_timeout_seconds"] = 0
    assert app.load_config()["request"]["default_timeout_seconds"] == 60
    path.write_text("[request]\ndefault_timeout_seconds=25", encoding="utf8")
    assert app.load_config()["request"]["default_timeout_seconds"] == 25
    assert app.main(["status", "--dry-run"]) == 0
    capsys.readouterr()
    path.write_text("[request]\ndefault_timeout_seconds=0", encoding="utf8")
    for args in (["status"], ["file", "+export", "--path", "bad.jpg"], ["canvas", "+sample-color", "--help"]):
        assert app.main([*args, "--dry-run"]) == 1
        error = json.loads(capsys.readouterr().out)["error"]
        assert error["code"] == "INVALID_PARAMS" and "Invalid configuration" in error["message"]
    path.unlink()
    assert app.main(["status", "--dry-run"]) == 0


def test_common_request_uses_default_timeout_from_actual_config_read(runtime_env, monkeypatch, capsys):
    now = [50.0]
    monkeypatch.setattr(protocol, "monotonic", lambda: now[0])

    def load_short_timeout():
        now[0] += 2
        return {**runtime_env, "request": {"default_timeout_seconds": 1}}

    monkeypatch.setattr(app, "load_config", load_short_timeout)
    assert app.main(["status", "--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "TIMEOUT"
    assert app.main(["status", "--timeout", "5", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_common_requests_recheck_config_after_config_dir_change(runtime_env, tmp_path, monkeypatch, capsys):
    assert app.main(["status", "--dry-run"]) == 0
    capsys.readouterr()
    new = tmp_path / "another"
    new.mkdir()
    (new / "config.toml").write_text("[request]\ndefault_timeout_seconds=0", encoding="utf8")
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(new))
    assert app.main(["status", "--dry-run"]) == 1
    assert "Invalid configuration" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_mixed_batch_reuses_decoded_input_but_checks_every_step(runtime_env, capsys, monkeypatch, tmp_path):
    now = [100.0]
    monkeypatch.setattr(protocol, "monotonic", lambda: now[0])
    original = json.loads
    steps = [dict(domain="canvas", command="+sample-color", params={"x": 1, "y": 2}),
             dict(domain="file", command="+export", params={"path": str(tmp_path / "out.png")})]
    encoded = json.dumps(steps)
    calls = []

    def timed_loads(text, *args, **kwargs):
        if text == encoded:
            calls.append(text)
            now[0] += 2
        return original(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", timed_loads)
    argv = ["batch", "--dry-run", "--steps", encoded]
    assert app.main([*argv, "--timeout", "1"]) == 1
    assert original(capsys.readouterr().out)["error"]["code"] == "TIMEOUT"
    assert calls == [encoded]
    assert app.main(argv) == 0
    params = original(capsys.readouterr().out)["result"]["request"]["params"]
    assert params["steps"][1]["params"]["overwrite"] is False
    assert calls == [encoded, encoded]
    steps[1]["params"]["fast_png"] = 1
    assert app.main(["batch", "--dry-run", "--steps", json.dumps(steps)]) == 1
    error = original(capsys.readouterr().out)["error"]
    assert error["code"] == "INVALID_PARAMS" and "step 2" in error["message"]


def test_late_config_import_excludes_only_loading_the_library(runtime_env, monkeypatch, capsys):
    from functools import cache
    from types import SimpleNamespace

    now = [50.0]
    monkeypatch.setattr(protocol, "monotonic", lambda: now[0])
    read_cost = [0.1]

    def read_file():
        now[0] += read_cost[0]
        return runtime_env

    @cache
    def import_config():
        now[0] += 2
        return SimpleNamespace(load_config=read_file)

    monkeypatch.setattr(app, "_config_module", import_config)
    argv = ["status", "--dry-run", "--timeout", "1"]
    assert app.main(argv) == 0
    assert not import_config.cache_info().currsize
    (protocol.config_dir() / "config.toml").write_text("[request]", encoding="utf8")
    assert app.main(argv) == 0
    assert import_config.cache_info().currsize == 1
    capsys.readouterr()
    read_cost[0] = 1.5
    assert app.main(argv) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "TIMEOUT"
