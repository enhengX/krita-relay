import json

import pytest

from krita_relay import app
from krita_relay.contract.registry.catalog import lookup, mounted

pytestmark = pytest.mark.usefixtures("runtime_env")


def test_schema_and_help_match_the_catalog(capsys):
    expected = {(entry.domain, entry.command) for entry in mounted()}
    assert app.main(["schema"]) == 0
    result = json.loads(capsys.readouterr().out)["result"]
    assert len(result["commands"]) == len(expected)
    assert {(item["domain"], item["command"]) for item in result["commands"]} == expected

    parser = app.build_parser()
    help_commands = set()
    for action in parser._actions:
        if not hasattr(action, "choices") or not isinstance(action.choices, dict):
            continue
        for name, child in action.choices.items():
            sub = next((a for a in child._actions if isinstance(getattr(a, "choices", None), dict)), None)
            if name == "schema":
                help_commands |= {("schema", "list"), ("schema", "inspect")}
            elif sub:
                assert app.main([name, "--help"]) == 0
                help_text = capsys.readouterr().out
                for cmd in sub.choices:
                    assert cmd in help_text
                    help_commands.add((name, cmd))
            else:
                help_commands.add(("cli", name))
    assert help_commands == expected


@pytest.mark.parametrize("group,doc,layer", [
    ("skill", False, False), ("bridge", False, False), ("file", True, False),
    ("geometry", True, False), ("layer", True, True), ("canvas", True, True),
])
def test_group_help_offers_targets_accepted_by_its_commands(group, doc, layer, capsys):
    assert app.main([group, "--help"]) == 0
    output = capsys.readouterr().out
    assert ("--doc" in output) is doc
    assert ("--layer" in output) is layer


@pytest.mark.parametrize("args", [
    ["unknown"], ["layer", "+unknown"], ["geometry", "+rotate"],
    ["adjust", "+monochrome", "--unknown"], ["canvas", "+view", "--max-siz", "64"],
])
def test_unmounted_commands_and_unknown_flags_fail_during_parsing(args, capsys):
    assert app.main(args) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["domain"] == "cli" and output["command"] == "(parse-error)"
    assert output["error"]["code"] == "INVALID_PARAMS"


def test_global_extraction_option_arity_matches_command_schemas():
    expected = {flag for entry in mounted() for flag, kind, _ in app._parser_fields(entry.model)
                if kind != "boolean"}
    assert app._value_taking_options() == expected


def test_parser_generates_schema_only_once_per_model_in_fresh_process():
    import subprocess
    import sys

    code = """
from collections import Counter
import json
from pydantic import BaseModel
from krita_relay.contract.registry.catalog import CATALOG, lookup

counts = Counter()
original = BaseModel.model_json_schema.__func__

def counted(cls, *args, **kwargs):
    counts[cls] += 1
    return original(cls, *args, **kwargs)

BaseModel.model_json_schema = classmethod(counted)
from krita_relay import app
assert not counts
assert app.main(["adjust", "+recolor", "--source-color", "#FF0000", "--target-color", "#00FF00", "--dry-run"]) == 0
assert counts == {lookup("adjust", "+recolor").model: 1}

# The batch can validate nested models whose own CLI schema was never requested.
rect = dict(x=0, y=0, width=10, height=10)
steps = [dict(domain="annotate", command="+shape", params=dict(items=[dict(kind="rect", rect=rect)]))]
assert app.main(["batch", "--steps", json.dumps(steps), "--dry-run"]) == 0
assert counts[lookup("annotate", "+shape").model] == 0
app.build_parser()
assert sum(counts.values()) <= len({entry.model for entry in CATALOG})
assert max(counts.values()) == 1
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_configured_view_default_is_independent_per_schema():
    view = lookup("canvas", "+view")
    first = app._command_schema(view, {"canvas": {"view_max_size": 768}})
    second = app._command_schema(view, {"canvas": {"view_max_size": 2048}})
    assert first["params"]["properties"]["max_size"]["default"] == 768
    assert second["params"]["properties"]["max_size"]["default"] == 2048
