"""The live harness must never install over a user's Krita or rely on their session."""
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.krita_live import portable


@pytest.mark.parametrize("name", ["Krita.exe", "KRITARUNNER.EXE", "other.exe", None])
def test_portable_rejects_running_krita_and_unreadable_process_list(monkeypatch, name):
    # Do not require tasklist or a desktop in the source regression suite.
    rows = b"" if name is None else f'"{name}","456","Desktop","1","87 K"\n'.encode("ascii")
    monkeypatch.setattr(portable, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("SystemRoot", "/test-root")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: rows)
    if name == "other.exe":
        portable._require_idle()
    else:
        with pytest.raises(RuntimeError):
            portable._require_idle()


def _put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8")


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    source = tmp_path / "krita-source"
    run = tmp_path / "checks"
    bridge = tmp_path / "bridge"
    probe = tmp_path / "probe.py"
    plugins = source / "share/krita/pykrita"
    _put(source / "bin/krita.exe", "inert")
    _put(source / "bin/kritarc", "prior settings")
    _put(plugins / "krita_relay_bridge/stale.py", "old code")
    _put(plugins / "kr4_probe/__init__.py", "old probe")
    _put(plugins / "other/plugin.py", "other")
    _put(bridge / "krita_relay_bridge/__init__.py", "current code")
    _put(bridge / "krita_relay_bridge.desktop", "current descriptor")
    _put(probe, "current probe")
    host = SimpleNamespace(pid=713, returncode=None)

    def wait(*, timeout):
        assert (run / "finish").is_file()
        host.returncode = 0
        return 0

    host.wait = wait
    host.poll = lambda: host.returncode
    called = []
    monkeypatch.setattr(portable, "_require_idle", lambda: called.append("check"))

    def start(app, directory, env):
        assert called == ["check", "check"]
        assert directory == run
        assert app.is_relative_to(run)
        assert (app / "bin/krita.exe").read_text() == "inert"
        assert (app / "bin/kritarc").read_text() == (Path(env["LOCALAPPDATA"]) / "kritarc").read_text()
        assert "enable_kr4_probe=true" in (app / "bin/kritarc").read_text()
        assert "enable_krita_relay_bridge=true" in (app / "bin/kritarc").read_text()
        return host

    monkeypatch.setattr(portable, "_start", start)
    return SimpleNamespace(source=source, run=run, bridge=bridge, probe=probe, process=host)


@pytest.mark.parametrize("kind", ["folder", "flat-zip", "nested-zip"])
def test_portable_uses_private_copy_and_preserves_original(sandbox, kind, monkeypatch, assert_private):
    source = sandbox.source
    if kind != "folder":
        archive = source.with_suffix(".zip")
        with ZipFile(archive, "w") as package:
            for path in source.rglob("*"):
                if path.is_file():
                    package.write(path, path.relative_to(source if kind == "flat-zip" else source.parent))
        source = archive
    monkeypatch.setenv("PYTHONPATH", "preexisting")
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", "preexisting")
    with portable.portable_krita(source, sandbox.run, sandbox.probe, bridge=sandbox.bridge) as host:
        assert host.pid == 713 and (host.run / "pid").read_text() == "713"
        env = host.env
        assert "PYTHONPATH" not in env and env["QT_QPA_PLATFORM"] == "windows"
        assert env["LOGNAME"].startswith("kr4-") and env["KR4_RUN"] == str(host.run)
        assert os.environ["KRITA_RELAY_CONFIG_DIR"] == os.environ["PYTHONPATH"] == "preexisting"
        for key in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME",
                    "KRITA_RELAY_CONFIG_DIR", "KRITA_RELAY_CACHE_DIR", "KRITA_RELAY_PYKRITA_DIR"):
            directory = Path(env[key])
            assert directory.is_dir() and directory.is_relative_to(host.run)
        for key in ("KRITA_RELAY_CONFIG_DIR", "KRITA_RELAY_CACHE_DIR"):
            assert_private(Path(env[key]), 0o700)
        plugins = Path(env["KRITA_RELAY_PYKRITA_DIR"])
        assert (plugins / "kr4_probe/__init__.py").read_text() == "current probe"
        assert (plugins / "krita_relay_bridge/__init__.py").read_text() == "current code"
        assert (plugins / "krita_relay_bridge.desktop").read_text() == "current descriptor"
        assert not (plugins / "krita_relay_bridge/stale.py").exists()
        assert (plugins / "other/plugin.py").read_text() == "other"
    assert (host.run / "finish").is_file() and not plugins.exists()
    assert (sandbox.source / "bin/kritarc").read_text() == "prior settings"
    assert (sandbox.source / "share/krita/pykrita/krita_relay_bridge/stale.py").read_text() == "old code"


def test_portable_refuses_reused_or_nested_run(sandbox):
    _put(sandbox.run / "old.txt", "previous")
    for run in (sandbox.run, sandbox.source / "run"):
        with pytest.raises(ValueError):
            with portable.portable_krita(sandbox.source, run, sandbox.probe, bridge=sandbox.bridge):
                pytest.fail("must not start")
    assert (sandbox.run / "old.txt").read_text() == "previous"
    assert not (sandbox.source / "run").exists()


def test_portable_refuses_session_started_during_preparation(sandbox, monkeypatch):
    def require_idle():
        if sandbox.run.exists():
            raise RuntimeError("session appeared")

    monkeypatch.setattr(portable, "_require_idle", require_idle)
    with pytest.raises(RuntimeError, match="session appeared"):
        with portable.portable_krita(sandbox.source, sandbox.run, sandbox.probe, bridge=sandbox.bridge):
            pytest.fail("must not start")
    assert not list(sandbox.run.glob("host-*"))


def test_portable_cleanup_preserves_test_failure(sandbox):
    with pytest.raises(ValueError, match="fixture failed"):
        with portable.portable_krita(sandbox.source, sandbox.run, sandbox.probe, bridge=sandbox.bridge):
            raise ValueError("fixture failed")
    assert (sandbox.run / "finish").is_file() and not list(sandbox.run.glob("host-*"))


def test_portable_leaves_live_host_and_its_files_alone_on_timeout(sandbox):
    def wait(*, timeout):
        raise subprocess.TimeoutExpired("krita", timeout)

    sandbox.process.wait = wait
    with pytest.raises(TimeoutError, match="PID 713"):
        with portable.portable_krita(sandbox.source, sandbox.run, sandbox.probe, bridge=sandbox.bridge) as host:
            plugins = Path(host.env["KRITA_RELAY_PYKRITA_DIR"])
    assert plugins.is_dir() and (sandbox.run / "finish").is_file()


def test_portable_rejects_unsafe_archive_paths(sandbox):
    archive = sandbox.source.with_suffix(".zip")
    with ZipFile(archive, "w") as package:
        package.writestr("../outside", "unexpected")
    with pytest.raises(ValueError, match="Invalid path"):
        with portable.portable_krita(archive, sandbox.run, sandbox.probe, bridge=sandbox.bridge):
            pytest.fail("must not start")
    assert not (sandbox.run / "outside").exists() and not list(sandbox.run.glob("host-*"))
