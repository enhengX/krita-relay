"""Cold catalog queries and repeated use of the CLI in one interpreter."""
import json
import subprocess
import sys

import pytest

from krita_relay import app
from krita_relay.contract.wire import protocol


pytestmark = pytest.mark.usefixtures("runtime_env")


def test_catalog_queries_do_not_load_parameter_models():
    code = """
import contextlib, io, json, sys
from krita_relay import app
from krita_relay.contract.registry.catalog import mounted
queries = [["schema"], ["--version"], ["-V"], ["-h"], ["--help"]]
queries += [[e.argv[0], "--help"] for e in mounted() if len(e.argv) > 1]
for args in queries:
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert app.main(args) == 0
    if args == ["schema"]:
        assert json.loads(out.getvalue())["result"]["commands"] == [e.summary_schema() for e in mounted()]
    else:
        assert out.getvalue().strip()
assert "krita_relay.contract.registry.models" not in sys.modules
assert "krita_relay.validation" not in sys.modules
assert "krita_relay.kernel" not in sys.modules
"""
    subprocess.run([sys.executable, "-B", "-c", code], check=True)


@pytest.mark.parametrize("args", [
    ["--version"], ["--help"], ["adjust", "-h"], ["schema", "--help"], ["schema"],
])
def test_catalog_queries_match_regular_parser_and_observe_config_changes(args, capsys):
    def run():
        result = app.main(args)
        output = capsys.readouterr().out
        if output.startswith("{"):
            output = json.loads(output)
            output.pop("request_id")
        return result, output

    cold = run()
    assert cold[0] == 0
    path = protocol.config_dir() / "config.toml"
    path.write_text("[request]\ndefault_timeout_seconds = 30\n", encoding="utf8")
    assert run() == cold
    path.write_text("[request]\ndefault_timeout_seconds = 0\n", encoding="utf8")
    code, error = run()
    assert code == 1 and error["error"]["code"] == "INVALID_PARAMS"
    assert "Invalid configuration" in error["error"]["message"]


@pytest.mark.parametrize("args,first,field,value,default", [
    (["undo", "+undo"], ["--steps", "2"], "steps", 2, 1),
    (["adjust", "+recolor", "--source-color", "#ff0000", "--target-color", "#00ff00"],
     ["--use-selection"], "use_selection", True, False),
    (["canvas", "+view"], ["--max-size", "700"], "max_size", 700, 1024),
])
def test_reusing_parser_does_not_reuse_values(args, first, field, value, default, capsys):
    def params(extra):
        assert app.main([*args, *extra, "--dry-run"]) == 0
        return json.loads(capsys.readouterr().out)["result"]["request"]["params"]

    assert params(first)[field] == value
    assert app.main([*args, "--unknown-option", "--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out)["command"] == "(parse-error)"
    assert params([])[field] == default


def test_request_deadline_includes_configuration_and_argument_validation(capsys, monkeypatch, runtime_env):
    clock = [100.0]
    monkeypatch.setattr(protocol, "monotonic", lambda: clock[0])

    def read_config():
        clock[0] += 2
        return runtime_env

    monkeypatch.setattr(app, "load_config", read_config)
    assert app.main(["status", "--timeout", "1", "--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "TIMEOUT"
