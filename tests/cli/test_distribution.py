"""Both release build paths must function outside the source checkout."""
from configparser import ConfigParser
from email import message_from_bytes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest
from krita_relay_bridge.version import PLUGIN_VERSION

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ("krita-relay",)
SKILL_FILES = (
    "SKILL.md",
    "references/color.md",
    "references/geometry.md",
    "references/annotate.md",
)
COMMAND_DRY_RUNS = (
    ("canvas", "+view", "--grid", "--show-selection", "--backdrop", "checker"),
    ("canvas", "+sample-color", "--x", "1", "--y", "2"),
    ("canvas", "+find-color", "--color", "#990000"),
    ("canvas", "+analyze"),
    ("canvas", "+snapshot"),
    ("canvas", "+diff", "--before", "0" * 32, "--preserve-alpha"),
    ("layer", "+fill", "--color", "#12345678", "--position", "bottom"),
    ("layer", "+import", "--path", "/tmp/input.png"),
    ("adjust", "+monochrome", "--ignore-selection"),
    ("adjust", "+enhance", "--mode", "backlight"),
    ("adjust", "+recolor", "--source-color", "#FFCC00", "--target-color", "#2266FF"),
    ("adjust", "+replace-color", "--source-color", "#000000", "--target-color", "#555555"),
    ("adjust", "+keep-color", "--use-selection"),
    ("layer", "+remove-background", "--color", "#ffffff"),
    ("layer", "+line-art", "--paper", "240"),
    ("annotate", "+spotlight", "--rect", '{"x":0,"y":0,"width":20,"height":10}'),
    ("annotate", "+magnify", "--rect", '{"x":0,"y":0,"width":20,"height":10}'),
    ("geometry", "+crop", "--aspect-ratio", "16:9"),
    ("geometry", "+resize-canvas", "--width", "100", "--height", "100"),
    ("geometry", "+scale", "--width", "100"),
    ("geometry", "+orient", "--flip", "horizontal"),
    ("retouch", "+pixelate", "--rect", '{"x":0,"y":0,"width":10,"height":10}'),
    ("annotate", "+text", "--text", "Label", "--x", "10", "--y", "20"),
    ("annotate", "+shape", "--kind", "rect", "--rect", '{"x":0,"y":0,"width":20,"height":10}'),
    ("file", "+open", "--path", "/tmp/input.png"),
    ("file", "+export", "--path", "/tmp/output.png", "--overwrite", "--fast-png"),
    ("file", "+save-copy", "--path", "/tmp/copy.kra"),
    ("skill", "install", "--dest", "/tmp/skills"),
)
LOCAL_FILES = (
    "artifacts/results.json",
    "local/example/source.py",
    "docs/notes.md",
    "AGENTS.md",
    ".local/scripts/internal.py",
    ".DS_Store",
    "bridge/krita_relay_bridge/.env.local",
    "bridge/krita_relay_bridge/.local/diagnostic.py",
    "bridge/krita_relay_bridge/portrait.png",
    "skills/krita-relay/AGENTS.md",
    "skills/krita-relay/references/private-notes.md",
    "cli/src/krita_relay/.local/scratch.py",
    "tests/working-copy.kra",
)


def run(argv, *, cwd, env):
    result = subprocess.run([str(arg) for arg in argv], cwd=cwd, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def stage_checkout(tmp_path):
    """Exercise the package allowlist when testing directly from a checkout."""
    # Exercise the package rules even when Hatchling skips VCS ignores for
    # a checkout staged inside an ignored workspace.
    build_source = tmp_path / ".local" / "source"
    shutil.copytree(ROOT, build_source, ignore=shutil.ignore_patterns(
        ".*", "__pycache__", "dist", "docs", "artifacts", "local", "AGENTS.md",
    ))
    for name in (".gitignore", ".python-version"):
        shutil.copy2(ROOT / name, build_source / name)
    if (ROOT / ".github").is_dir():
        shutil.copytree(ROOT / ".github", build_source / ".github")
    else:
        ci_file = build_source / ".github" / "workflows" / "ci.yml"
        ci_file.parent.mkdir(parents=True, exist_ok=True)
        ci_file.write_text("name: CI\n")
    if not (ROOT / "assets").is_dir():
        asset_file = build_source / "assets" / "crop.png"
        asset_file.parent.mkdir(parents=True, exist_ok=True)
        asset_file.write_bytes(b"demo")
    for name in LOCAL_FILES:
        path = build_source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Private test file")
    return build_source


@pytest.mark.parametrize("build_path", ["wheel", "sdist-wheel"])
def test_isolated_release_has_entrypoint_contract_and_bundled_plugin(tmp_path, build_path):
    env = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "VIRTUAL_ENV"}}
    env["PYTHONNOUSERSITE"] = "1"
    uv = shutil.which("uv")
    assert uv
    if "KRITA_RELAY_DIST_DIR" in env:
        # CI must exercise the files intended for publication. Never replace a missing artifact.
        dist = Path(env.pop("KRITA_RELAY_DIST_DIR"))
    else:
        dist = tmp_path / "dist"
        kind = "--wheel" if build_path == "wheel" else "--sdist"
        run([uv, "build", kind, "--out-dir", dist], cwd=stage_checkout(tmp_path), env=env)
    if build_path == "sdist-wheel":
        sdist, = dist.glob("*.tar.gz")
        unpack = tmp_path / "unpack"
        unpack.mkdir()
        with tarfile.open(sdist) as archive:
            archive.extractall(unpack, filter="data")
        source = next(unpack.iterdir())
        # Hatchling includes the repository's ignore file in source distributions.
        assert {p.name for p in source.iterdir()} <= {
            "LICENSE", "README.md", "README.zh-CN.md", "INSTALL.md", "SECURITY.md", "CHANGELOG.md", "CONTRIBUTING.md",
            "pyproject.toml", "uv.lock", ".python-version", ".gitignore", "cli", "bridge", "scripts",
            "skills", "tests", "PKG-INFO",
        }
        assert not (source / "assets").exists()
        assert not (source / ".github").exists()
        if (source / ".gitignore").exists():
            assert (source / ".gitignore").read_bytes() == (ROOT / ".gitignore").read_bytes()
        assert (source / "scripts/sync_protocol.py").is_file()
        for name in ("__main__", "client", "fixtures", "portable", "probe", "stress"):
            assert (source / "scripts/krita_live" / (name + ".py")).is_file()
        assert (source / "uv.lock").is_file()
        assert (source / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
        assert (source / "README.zh-CN.md").is_file()
        assert (source / "INSTALL.md").read_bytes() == (ROOT / "INSTALL.md").read_bytes()
        assert (source / "SECURITY.md").is_file() and (source / "CHANGELOG.md").is_file()
        assert (source / "tests/cli/test_annotate_commands.py").is_file()
        for name in LOCAL_FILES:
            assert not (source / name).exists()
        assert not any(p.name == "__pycache__" or p.suffix == ".pyc" or p.name == ".DS_Store"
                       for p in source.rglob("*"))
        # Only the temporary test install uses this rebuilt wheel.
        dist = tmp_path / "from-sdist"
        run([uv, "build", "--wheel", "--out-dir", dist], cwd=source, env=env)
    wheel, = dist.glob("*.whl")
    venv = tmp_path / "release"
    run([uv, "venv", "--python", sys.executable, venv], cwd=tmp_path, env=env)
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    with ZipFile(wheel) as archive:
        members = archive.namelist()
        top_levels = {name.split("/", 1)[0] for name in members}
        assert top_levels == {"krita_relay", f"krita_relay-{PLUGIN_VERSION}.dist-info"}
        metadata_path = next(name for name in members if name.endswith(".dist-info/METADATA"))
        metadata = message_from_bytes(archive.read(metadata_path))
        assert metadata["Version"] == PLUGIN_VERSION
        assert "krita_relay/windows.py" in members
        description = metadata.get_payload()
        assert "uv tool install krita-relay\nkrita-relay setup" in description.replace("\r\n", "\n")
        assert "Repository, https://github.com/enhengX/krita-relay" in metadata.get_all("Project-URL")
        assert "krita-relay bridge install" in description
        assert "https://invent.kde.org/graphics/krita" in description
        assert "https://github.com/jowinjohnchemban/kritapilot" in description
        assert "](assets/" not in description and 'src="assets/' not in description
        assert metadata["License-Expression"] == "MIT"
        assert "LICENSE" in metadata.get_all("License-File", [])
        license_path = metadata_path.removesuffix("METADATA") + "licenses/LICENSE"
        assert archive.read(license_path) == (ROOT / "LICENSE").read_bytes()
        assert not {Path(name).name for name in LOCAL_FILES}.intersection(Path(name).name for name in members)
        assert not any(name.startswith(("assets/", ".github/")) or name.endswith("CONTRIBUTING.md") for name in members)
        assert not any(name.endswith(".pyc") for name in members)
    run([uv, "pip", "install", "--python", python, wheel], cwd=tmp_path, env=env)
    env["KRITA_RELAY_CONFIG_DIR"] = str(tmp_path / "config")
    env["KRITA_RELAY_CACHE_DIR"] = str(tmp_path / "cache")
    env["KRITA_RELAY_PYKRITA_DIR"] = str(tmp_path / "pykrita")
    executable = scripts / ("krita-relay.exe" if os.name == "nt" else "krita-relay")
    assert run([executable, "--version"], cwd=tmp_path, env=env).strip() == PLUGIN_VERSION
    assert "Control Krita" in run([executable, "--help"], cwd=tmp_path, env=env)
    schema = json.loads(run([executable, "schema"], cwd=tmp_path, env=env))
    assert len(schema["result"]["commands"]) == 37
    batch = json.loads(run([executable, "batch", "--steps", '[{"domain":"canvas","command":"+analyze"}]',
                            "--dry-run"], cwd=tmp_path, env=env))
    assert batch["result"]["request"]["params"]["steps"][0]["params"]["limit"] == 5
    setup_args = [] if build_path == "wheel" else ["--target", "claude"]
    project = tmp_path / "photo project"
    project.mkdir()
    setup = json.loads(run([executable, "setup", *setup_args], cwd=project, env=env))["result"]
    assert setup["permissions"] == "ok" and setup["bridge"]["plugin_version"] == PLUGIN_VERSION
    assert "krita-relay doctor" in setup["next_step"]
    assert (tmp_path / "pykrita/krita_relay_bridge/plugin.py").is_file()
    skill_dir = project / (".claude" if setup_args else ".agents") / "skills/krita-relay"
    assert Path(setup["skill"]["path"]) == skill_dir.resolve()
    assert (skill_dir / "SKILL.md").read_bytes() == (ROOT / "skills/krita-relay/SKILL.md").read_bytes()
    custom = skill_dir / "notes.md"
    custom.write_text("keep")
    blocked = subprocess.run([executable, "setup", *setup_args], cwd=project, env=env, capture_output=True, timeout=30)
    assert blocked.returncode == 1 and custom.read_text() == "keep"
    error = json.loads(blocked.stdout)["error"]
    assert error["code"] == "INVALID_PARAMS" and error["details"]["bridge"]["installed"]
    assert "krita-relay skill install" in error["message"]
    installed = json.loads(run([executable, "bridge", "install"], cwd=tmp_path, env=env))
    assert installed["ok"] and installed["result"]["plugin_version"] == PLUGIN_VERSION
    skill_dest = tmp_path / "installed-skills"
    skill_installed = json.loads(run([executable, "skill", "install", "--dest", skill_dest], cwd=tmp_path, env=env))
    assert skill_installed["ok"] and skill_installed["result"]["installed"] is True
    installed_skill_dir = skill_dest / "krita-relay"
    assert {p.relative_to(installed_skill_dir).as_posix() for p in installed_skill_dir.rglob("*") if p.is_file()} == set(SKILL_FILES)
    for rel in SKILL_FILES:
        assert (installed_skill_dir / rel).read_bytes() == (ROOT / "skills/krita-relay" / rel).read_bytes()
    crop = json.loads(run([executable, "geometry", "+crop", "--aspect-ratio", "16:9", "--dry-run"], cwd=tmp_path, env=env))
    assert crop["result"]["request"]["params"] == {
        "x": None, "y": None, "width": None, "height": None,
        "aspect_ratio": "16:9", "anchor": "center",
        "coord_space": "doc", "coord_region": None,
    }
    for args in COMMAND_DRY_RUNS:
        args = [str(tmp_path / Path(arg).name) if arg.startswith("/tmp/") else arg for arg in args]
        dry = json.loads(run([executable, *args, "--dry-run"], cwd=tmp_path, env=env))
        assert dry["ok"] and dry["result"]["request"]["command"] == args[1]
    algorithm = """import importlib.util
import numpy as np
from krita_relay.imaging import pixels, geom
import krita_relay.canvas
for depth,order,dtype in [('U8','BGRA','u1'),('U16','BGRA','<u2'),('F16','RGBA','<f2'),('F32','RGBA','<f4')]:
    data=np.array([0,0,1,1],dtype=dtype).tobytes()
    meta={'width':1,'height':1,'color_depth':depth,'channel_order':order}
    assert pixels.encode(pixels.decode(data,meta),meta)==data
assert geom.aspect_crop(400,300,16/9)==(0,38,400,225)
assert importlib.util.find_spec('PyQt6') is None and importlib.util.find_spec('PyQt5') is None
"""
    run([python, "-c", algorithm], cwd=tmp_path, env=env)
    paths = json.loads(run([python, "-c", "import json,krita_relay.contract.wire.protocol as w,krita_relay.contract.registry.catalog as r,krita_relay;print(json.dumps([w.__file__,r.__file__,krita_relay.__file__]))"], cwd=tmp_path, env=env))
    assert all(str(venv) in path and str(ROOT) not in path for path in paths)
    plugin = Path(env["KRITA_RELAY_PYKRITA_DIR"])
    descriptor = ConfigParser()
    descriptor.read(plugin / "krita_relay_bridge.desktop")
    declared = descriptor["Desktop Entry"]["X-KDE-PluginInfo-Version"]
    assert declared == PLUGIN_VERSION == installed["result"]["plugin_version"]
    package = plugin / "krita_relay_bridge"
    assert (package / "plugin.py").is_file()
    assert (package / "version.py").read_text() == (ROOT / "bridge/krita_relay_bridge/version.py").read_text()
    assert (package / "protocol.py").read_bytes() == (ROOT / "cli/src/krita_relay/contract/wire/protocol.py").read_bytes()
    assert not list(package.rglob("*.pyc"))

    bridge_source = ROOT / "bridge"
    expected = {p.relative_to(bridge_source): p.read_bytes() for p in bridge_source.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".DS_Store"}
    actual = {p.relative_to(plugin): p.read_bytes() for p in plugin.rglob("*") if p.is_file()}
    assert actual == expected
    assert "PROTOCOL_VERSION = 1" in (package / "protocol.py").read_text()
    resources = Path(json.loads(run([python, "-c", "import json,pathlib,krita_relay;print(json.dumps(str(pathlib.Path(krita_relay.__file__).parent/'skill_resources')))"], cwd=tmp_path, env=env)))
    assert sorted(path.name for path in resources.iterdir() if path.is_dir()) == list(SKILLS)
    skill_dir = resources / "krita-relay"
    actual_skill_files = {p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*") if p.is_file()}
    assert actual_skill_files == set(SKILL_FILES)
    for rel in SKILL_FILES:
        assert (skill_dir / rel).read_bytes() == (ROOT / "skills/krita-relay" / rel).read_bytes()
