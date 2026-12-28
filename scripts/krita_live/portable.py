"""Run a trusted Windows Krita distribution with a disposable Bridge and QA plugin."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from krita_relay.paths import ensure_private_dir


ROOT = Path(__file__).resolve().parents[2]
_PLUGINS = Path("share/krita/pykrita")
_SKIP = {"kr4_probe", "kr4_probe.desktop", "krita_relay_bridge", "krita_relay_bridge.desktop", "kritarc", "__pycache__"}
_PROBE_ENTRY = """[Desktop Entry]
Type=Service
ServiceTypes=Krita/PythonPlugin
X-KDE-Library=kr4_probe
X-Python-2-Compatible=false
Name=Isolated host checks
Comment=Disposable generated layers only
X-KDE-PluginInfo-Name=kr4_probe
X-KDE-PluginInfo-Version=1.0
"""
_CONFIG = "[python]\nenable_krita_relay_bridge=true\nenable_kr4_probe=true\n"


@dataclass(frozen=True)
class Host:
    run: Path
    process: subprocess.Popen
    env: dict[str, str]

    @property
    def pid(self):
        return self.process.pid


def _require_idle():
    if sys.platform != "win32":
        raise RuntimeError("Portable Krita checks require Windows")
    tasklist = Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"
    try:
        rows = subprocess.check_output([str(tasklist), "/FO", "CSV", "/NH"], creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Cannot query running Krita sessions") from exc
    # Only compare the ASCII executable name. The remaining columns are localized.
    names = {row.split(b",", 1)[0].strip(b'"').lower() for row in rows.splitlines() if row.startswith(b'"')}
    if not names:
        raise RuntimeError("Unable to verify that Krita is closed")
    if names.intersection({b"krita.exe", b"kritarunner.exe"}):
        raise RuntimeError("Close existing Krita sessions before running isolated checks")


def _unpack(source, staging):
    if source.is_dir():
        def ignore(directory, names):
            skipped = [name for name in names if name.lower() in _SKIP]
            for name in names:
                if name in skipped:
                    continue
                info = (Path(directory) / name).lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("Use a clean portable distribution without symbolic links or junctions")
            return skipped

        shutil.copytree(source, staging, ignore=ignore, dirs_exist_ok=True)
        return staging
    with ZipFile(source) as archive:
        for member in archive.infolist():
            parts = member.filename.replace("\\", "/").split("/")
            if ".." in parts or not parts[0] or ":" in member.filename:
                raise ValueError("Invalid path in portable archive")
            if not any(part.lower() in _SKIP for part in parts):
                archive.extract(member, staging)
    candidates = [staging, *(p for p in staging.iterdir() if p.is_dir())]
    roots = [p for p in candidates if (p / "bin/krita.exe").is_file()]
    if len(roots) != 1:
        raise ValueError("Expected exactly one portable Krita installation in the archive")
    return roots[0]


def _prepare(app, run, bridge, probe):
    plugins = app / _PLUGINS
    if not (app / "bin/krita.exe").is_file() or not plugins.is_dir():
        raise ValueError("Expected a portable Krita root containing bin/krita.exe and share/krita/pykrita")
    shutil.copytree(bridge / "krita_relay_bridge", plugins / "krita_relay_bridge",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copyfile(bridge / "krita_relay_bridge.desktop", plugins / "krita_relay_bridge.desktop")
    (plugins / "kr4_probe").mkdir()
    shutil.copyfile(probe, plugins / "kr4_probe/__init__.py")
    (plugins / "kr4_probe.desktop").write_text(_PROBE_ENTRY, encoding="utf8")

    profile = run / "profile"
    local, roaming = profile / "AppData/Local", profile / "AppData/Roaming"
    temp = run / "temp"
    for directory in (local, roaming, temp):
        directory.mkdir(parents=True)
    for directory in (local, app / "bin"):
        (directory / "kritarc").write_text(_CONFIG, encoding="utf8")

    env = os.environ.copy()
    for variable in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        env.pop(variable, None)
    env.update(
        KR4_RUN=str(run), LOGNAME="kr4-" + secrets.token_hex(10),
        USERPROFILE=str(profile), HOME=str(profile), HOMEDRIVE=profile.drive, HOMEPATH=str(profile)[len(profile.drive):],
        APPDATA=str(roaming), LOCALAPPDATA=str(local), TEMP=str(temp), TMP=str(temp),
        KRITA_RELAY_CONFIG_DIR=str(ensure_private_dir(run / "config")),
        KRITA_RELAY_CACHE_DIR=str(ensure_private_dir(run / "cache")),
        KRITA_RELAY_PYKRITA_DIR=str(plugins), PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1", PYTHONUTF8="1", QT_QPA_PLATFORM="windows",
    )
    return env


def _start(app, run, env):
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    with (run / "stdout.log").open("xb") as out, (run / "stderr.log").open("xb") as err:
        return subprocess.Popen([str(app / "bin/krita.exe"), "--nosplash"], cwd=run, env=env,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=err, startupinfo=startup)


@contextmanager
def portable_krita(source: Path, run: Path, probe: Path, *, bridge: Path = ROOT / "bridge",
                   shutdown_timeout: float = 45):
    """Yield a new host. The caller checks the probe's ready signal and PID.

    The probe must service run/finish, closing only its own generated documents.
    Keep diagnostics and the profile. Leave a still-running process untouched.
    """
    _require_idle()
    source, run = Path(source).resolve(strict=True), Path(run).resolve()
    if run.is_relative_to(source):
        raise ValueError("Keep the run directory outside the portable installation")
    run.mkdir(parents=True, exist_ok=True)
    if any(run.iterdir()):
        raise ValueError("Choose an empty run directory")
    staging = Path(tempfile.mkdtemp(prefix="host-", dir=run))
    process = None
    try:
        app = _unpack(source, staging)
        env = _prepare(app, run, Path(bridge), Path(probe))
        _require_idle()  # Copying the portable tree can take several seconds.
        process = _start(app, run, env)
        try:
            (run / "pid").write_text(str(process.pid), encoding="ascii")
            yield Host(run, process, env)
        finally:
            (run / "finish").touch()
            try:
                code = process.wait(timeout=shutdown_timeout)
            except subprocess.TimeoutExpired:
                raise TimeoutError(f"Krita PID {process.pid} did not exit. Its copy remains in {staging}") from None
            if code:
                raise RuntimeError(f"Krita exited with code {code}. Inspect {run / 'stderr.log'}")
    finally:
        if process is None or process.poll() is not None:
            if staging.resolve().parent != run or not staging.name.startswith("host-"):
                raise RuntimeError("Unexpected staging path")
            shutil.rmtree(staging)
