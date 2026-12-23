import json
from pathlib import Path
import re
import shlex

from krita_relay import app
from krita_relay.contract.registry.catalog import mounted
from krita_relay.installer import SKILL_FILES, SKILL_NAME


SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / SKILL_NAME


def test_installed_skill_includes_all_linked_references():
    skill_text = (SKILL_DIR / "SKILL.md").read_text("utf-8")
    assert f"name: {SKILL_NAME}" in skill_text.split("---")[1].splitlines()
    files = {path.relative_to(SKILL_DIR).as_posix() for path in SKILL_DIR.rglob("*.md")}
    assert files == set(SKILL_FILES)
    assert set(re.findall(r"\((references/[^)]+)\)", skill_text)) == files - {"SKILL.md"}


def test_documented_examples_pass_cli_dry_run_and_cover_all_commands(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path))
    found = set()
    for rel in SKILL_FILES:
        text = (SKILL_DIR / rel).read_text("utf-8")
        examples = re.findall(r"(?:^|`)krita-relay ([^`\n]+)", text, re.MULTILINE)
        assert examples, rel
        for example in examples:
            args = [arg.replace("/absolute/", tmp_path.as_posix() + "/") for arg in shlex.split(example)]
            assert app.main([*args, "--dry-run"]) == 0, (rel, example)
            request = json.loads(capsys.readouterr().out)["result"]["request"]
            found.add((request["domain"], request["command"]))
    assert found == {(entry.domain, entry.command) for entry in mounted()}
