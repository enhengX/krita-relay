from pathlib import Path
import re
import shlex

from krita_relay import app
from krita_relay.contract.registry.catalog import mounted
from krita_relay.installer import SKILL_FILES, SKILL_NAME


SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / SKILL_NAME


def test_skill_covers_all_mounted_commands():
    skill_text = (SKILL_DIR / "SKILL.md").read_text()
    assert "name: krita-relay" in skill_text
    assert 'bins: ["krita-relay"]' in skill_text
    files = {path.relative_to(SKILL_DIR).as_posix() for path in SKILL_DIR.rglob("*.md")}
    assert files == set(SKILL_FILES)

    commands = {entry.argv for entry in mounted()}
    found = set()
    for raw in re.findall(r"`krita-relay ([^`]+)`", skill_text):
        words = raw.split()
        if words[0] == "schema" and len(words) > 1:
            found.add(("schema", "<domain>", "+<shortcut>"))
        else:
            found.add((words[0],) if (words[0],) in commands else tuple(words[:2]))
    assert found == commands


def test_documented_examples_pass_cli_dry_run(monkeypatch, tmp_path):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path))
    for path in (SKILL_DIR / "references").glob("*.md"):
        examples = [line for line in path.read_text().splitlines() if line.startswith("krita-relay ")]
        assert examples
        for example in examples:
            argv = shlex.split(example)
            assert app.main([*argv[1:], "--dry-run"]) == 0, example
