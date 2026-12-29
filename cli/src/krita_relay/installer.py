"""Install only the bridge and skill shipped in this CLI release."""
from __future__ import annotations

import ast
from importlib import resources
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile
import time
import uuid

from krita_relay.contract.wire import protocol
from .doctor import check_permissions
from .envelope import DetailedOpError
from .version import __version__

NAMES = ("krita_relay_bridge", "krita_relay_bridge.desktop")
BRIDGE_REQUIRED_FILES = ("__init__.py", "plugin.py", "version.py", "protocol.py", "transport.py")
SKILL_NAME = "krita-relay"
SKILL_FILES = (
    "SKILL.md",
    "references/annotate.md",
    "references/color.md",
    "references/geometry.md",
)
_SKILL_ALLOWED_DIRS = frozenset({"references"})
_SKILL_ALLOWED_FILES = frozenset(SKILL_FILES) | {".DS_Store"}


def setup(*, deadline_mono: float, **skill_options) -> dict:
    check_permissions()
    bridge = install_bridge(deadline_mono=deadline_mono)
    try:
        skill = install_skill(**skill_options, deadline_mono=deadline_mono)
    except (protocol.OpError, OSError) as exc:
        code, message = ((exc.code, exc.message) if isinstance(exc, protocol.OpError)
                         else (protocol.OPERATION_FAILED, str(exc)))
        raise DetailedOpError(
            code, f"Bridge installed, but skill installation failed. {message} "
            "Retry with 'krita-relay skill install' using the same skill options.",
            details={"bridge": bridge},
        ) from None
    next_step = bridge.pop("next_step")
    return {
        "permissions": "ok",
        "bridge": bridge,
        "skill": skill,
        "next_step": f"{next_step}, then run 'krita-relay doctor' to verify the connection",
    }


def _expand_path(raw: str | os.PathLike[str]) -> Path:
    try:
        path = Path(raw)
        if sys.platform == "win32" and path.parts and path.parts[0].startswith("~") and path.parts[0] != "~":
            # Windows synthesizes a sibling profile path even for nonexistent users.
            raise ValueError("Use ~ for the current user or specify an explicit path")
        return path.expanduser()
    except (RuntimeError, ValueError) as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, f"Invalid path {str(raw)!r}: {exc}") from None


def pykrita_dir() -> Path:
    override = os.environ.get("KRITA_RELAY_PYKRITA_DIR")
    if override:
        return _expand_path(override).absolute()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "krita" / "pykrita"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "krita" / "pykrita"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "krita" / "pykrita"


def _is_symlink(entry) -> bool:
    check = getattr(entry, "is_symlink", None)
    return bool(check()) if callable(check) else False


def _copy(source, target: Path, *, deadline_mono: float | None = None):
    if deadline_mono is not None:
        protocol.remaining(deadline_mono)
    if _is_symlink(source):
        raise OSError(f"Refusing to copy symlink: {source}")
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            if child.name not in ("__pycache__", ".DS_Store") and not child.name.endswith(".pyc"):
                _copy(child, target / child.name, deadline_mono=deadline_mono)
    else:
        target.write_bytes(source.read_bytes())


def _copy_skill_manifest(source, target: Path, *, deadline_mono: float | None = None):
    if _is_symlink(source):
        raise OSError(f"Refusing to copy symlinked skill directory: {source}")
    target.mkdir(parents=True, exist_ok=True)
    for rel in SKILL_FILES:
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        parts = rel.split("/")
        current = source
        for part in parts[:-1]:
            current = current.joinpath(part)
            if _is_symlink(current):
                raise OSError(f"Refusing to copy symlinked skill directory: {current}")
        item = current.joinpath(parts[-1])
        if _is_symlink(item):
            raise OSError(f"Refusing to copy symlinked skill file: {item}")
        if not item.is_file():
            raise OSError(f"Missing required skill file: {rel}")
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(item.read_bytes())


def _read_constant(source, rel_parts: tuple[str, ...], name: str, expected_type: type):
    try:
        text = source.joinpath(*rel_parts).read_text("utf-8")
        tree = ast.parse(text)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name:
                        value = ast.literal_eval(node.value)
                        if isinstance(value, expected_type) and not (expected_type is int and isinstance(value, bool)):
                            return value
    except (OSError, SyntaxError, ValueError):
        pass
    return None


def _read_plugin_version(source) -> str | None:
    return _read_constant(source, ("krita_relay_bridge", "version.py"), "PLUGIN_VERSION", str)


def _read_protocol_version(source) -> int | None:
    return _read_constant(source, ("krita_relay_bridge", "protocol.py"), "PROTOCOL_VERSION", int)


def _bundled_plugin_version(source) -> str:
    return _read_plugin_version(source) or __version__


def _mode_if_present(path: Path) -> int:
    # Python 3.14's Path.exists() and is_file() also return False on permission errors.
    try:
        return path.stat().st_mode
    except FileNotFoundError:
        return 0


def inspect_installed_bridge(target_dir: Path | None = None) -> dict:
    target = target_dir or pykrita_dir()
    base = {
        "installed": None,
        "partial": False,
        "broken_symlink": False,
        "invalid_type": False,
        "path": str(target),
        "plugin_version": None,
        "protocol_version": None,
        "symlink": False,
    }
    try:
        pkg = target / NAMES[0]
        desktop = target / NAMES[1]
        pkg_symlink = pkg.is_symlink()
        desktop_symlink = desktop.is_symlink()
        pkg_mode = _mode_if_present(pkg)
        desktop_mode = _mode_if_present(desktop)
        broken_symlink = (pkg_symlink and not pkg_mode) or (desktop_symlink and not desktop_mode)
        pkg_is_dir = stat.S_ISDIR(pkg_mode)
        desktop_is_file = stat.S_ISREG(desktop_mode)
        invalid_type = (bool(pkg_mode) and not pkg_is_dir) or (bool(desktop_mode) and not desktop_is_file)
        pkg_complete = pkg_is_dir and all(stat.S_ISREG(_mode_if_present(pkg / name)) for name in BRIDGE_REQUIRED_FILES)
        desktop_valid = desktop_is_file and "X-KDE-Library=krita_relay_bridge" in desktop.read_text(
            "utf-8", errors="ignore",
        )
        installed = bool(pkg_complete and desktop_valid)
        any_present = pkg_mode or desktop_mode or pkg_symlink or desktop_symlink
        partial = bool(any_present and not installed)
        plugin_version = _read_plugin_version(target) if pkg_is_dir else None
        protocol_version = _read_protocol_version(target) if pkg_is_dir else None
    except OSError as exc:
        return {**base, "error": str(exc)}
    return {
        "installed": installed,
        "partial": partial,
        "broken_symlink": broken_symlink,
        "invalid_type": invalid_type,
        "path": str(target),
        "plugin_version": plugin_version,
        "protocol_version": protocol_version,
        "symlink": bool(pkg_symlink or desktop_symlink),
    }


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _replace_path(source: Path, target: Path, deadline_mono: float | None = None) -> None:
    # On Windows a handle on a newly written file can briefly block a directory
    # rename. Preserve the original OSError so the caller can roll back a swap.
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            if deadline_mono is not None and protocol.monotonic() + delay >= deadline_mono:
                raise
            time.sleep(delay)
    os.replace(source, target)


def install_bridge(*, deadline_mono: float | None = None):
    source = resources.files("krita_relay").joinpath("bridge_resources")
    if not all(source.joinpath(name).is_dir() if "." not in name else source.joinpath(name).is_file()
               for name in NAMES):
        raise protocol.OpError(
            protocol.OPERATION_FAILED,
            "This installation has no bundled bridge resources; install a built CLI release or use scripts/dev_install_bridge.py for a development checkout",
        )
    target_dir = pykrita_dir()
    token = uuid.uuid4().hex[:8]
    staged: list[tuple[Path, Path, Path]] = []
    backups: list[Path] = []
    installed: list[Path] = []
    try:
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in NAMES:
            stage = target_dir / f".{name}.stage-{token}"
            backup = target_dir / f".{name}.bak-{token}"
            _remove_path(stage)
            _remove_path(backup)
            staged.append((stage, target_dir / name, backup))
            _copy(source.joinpath(name), stage, deadline_mono=deadline_mono)
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        for stage, target, backup in staged:
            if target.exists() or target.is_symlink():
                _replace_path(target, backup, deadline_mono)
                backups.append(backup)
            _replace_path(stage, target, deadline_mono)
            installed.append(target)
    except protocol.OpError:
        for stage, _, _ in staged:
            try:
                _remove_path(stage)
            except OSError:
                pass
        raise
    except OSError as exc:
        errors = [f"Cannot install the bridge: {exc}"]
        errors.extend(_rollback(staged, installed, backups))
        raise protocol.OpError(protocol.OPERATION_FAILED, ". ".join(errors)) from None

    warnings = _clean_backups(staged, backups, target_dir / f".bridge-{token}.tar", deadline_mono=deadline_mono)
    return {
        "installed": True,
        "path": str(target_dir),
        "plugin_version": _bundled_plugin_version(source),
        "protocol_version": protocol.PROTOCOL_VERSION,
        "next_step": "Start or restart Krita, enable KritaRelay Bridge in the Python Plugin Manager and restart Krita",
        **({"warnings": warnings} if warnings else {}),
    }


def _skill_source():
    bundled = resources.files("krita_relay").joinpath("skill_resources", SKILL_NAME)
    if bundled.is_dir() and bundled.joinpath("SKILL.md").is_file():
        return bundled
    parents = Path(__file__).resolve().parents
    if len(parents) > 3:
        checkout = parents[3] / "skills" / SKILL_NAME
        if checkout.is_dir() and (checkout / "SKILL.md").is_file():
            return checkout
    raise protocol.OpError(
        protocol.OPERATION_FAILED,
        "This installation has no bundled skill resources; install a built CLI release or run from a source checkout",
    )


def _skill_parent_dir(target: str | None, scope: str | None, dest: str | None) -> Path:
    if dest is not None:
        return _expand_path(dest).resolve()
    base = Path.cwd() if (scope or "project") == "project" else Path.home()
    folder = ".claude" if target == "claude" else ".agents"
    return (base / folder / "skills").resolve()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _check_skill_source_overlap(source, parent_dir: Path, target_path: Path) -> None:
    if not isinstance(source, os.PathLike):
        return
    try:
        source_path = Path(source).resolve()
    except OSError:
        return
    for candidate in (parent_dir, parent_dir.resolve()):
        for ancestor in (candidate, *candidate.parents):
            if _same_file(ancestor, source_path):
                raise protocol.OpError(
                    protocol.INVALID_PARAMS,
                    "Destination overlaps the bundled skill source directory",
                )
    if target_path.exists() and not target_path.is_symlink():
        for ancestor in (source_path, *source_path.parents):
            if _same_file(target_path, ancestor):
                raise protocol.OpError(
                    protocol.INVALID_PARAMS,
                    "Destination overlaps the bundled skill source directory",
                )


def _classify_existing_skill_target(target_path: Path) -> str:
    if target_path.is_symlink():
        return "symlink"
    if not target_path.is_dir():
        return "file"
    if (target_path / ".git").exists() or (target_path / ".git").is_symlink():
        return "unrelated"
    skill_md = target_path / "SKILL.md"
    if not (skill_md.is_file() and not skill_md.is_symlink()):
        return "unrelated"
    try:
        head = skill_md.read_text("utf-8", errors="ignore").splitlines()[:20]
    except OSError:
        return "unrelated"
    if not head or head[0].strip() != "---":
        return "unrelated"
    frontmatter: list[str] = []
    for line in head[1:]:
        if line.strip() == "---":
            break
        frontmatter.append(line.strip())
    if f"name: {SKILL_NAME}" not in frontmatter:
        return "unrelated"
    for root, dirs, files in os.walk(target_path, followlinks=False):
        root_path = Path(root)
        for name in dirs:
            entry = root_path / name
            rel = entry.relative_to(target_path).as_posix()
            if entry.is_symlink() or rel not in _SKILL_ALLOWED_DIRS:
                return "customized"
        for name in files:
            entry = root_path / name
            rel = entry.relative_to(target_path).as_posix()
            if entry.is_symlink() or rel not in _SKILL_ALLOWED_FILES:
                return "customized"
    return "managed"


def install_skill(
    *,
    target: str | None = "agents",
    scope: str | None = "project",
    dest: str | None = None,
    force: bool = False,
    deadline_mono: float | None = None,
) -> dict:
    source = _skill_source()
    parent_dir = _skill_parent_dir(target, scope, dest)
    if parent_dir.exists() and not parent_dir.is_dir():
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Destination parent is not a directory: {parent_dir}")
    target_path = parent_dir / SKILL_NAME
    _check_skill_source_overlap(source, parent_dir, target_path)
    if target_path.exists() or target_path.is_symlink():
        kind = _classify_existing_skill_target(target_path)
        if kind in ("file", "unrelated"):
            raise protocol.OpError(
                protocol.INVALID_PARAMS,
                f"Refusing to overwrite existing non-skill path at {target_path}; "
                "move or remove it manually, or choose another --dest",
            )
        if kind in ("customized", "symlink") and not force:
            raise protocol.OpError(
                protocol.INVALID_PARAMS,
                f"Existing skill destination at {target_path} is a symlink or contains unmanaged files; "
                "pass --force to replace it",
            )
    token = uuid.uuid4().hex[:8]
    stage = parent_dir / f".{SKILL_NAME}.stage-{token}"
    backup = parent_dir / f".{SKILL_NAME}.bak-{token}"
    staged = [(stage, target_path, backup)]
    backups: list[Path] = []
    installed: list[Path] = []
    keep_archive = False
    try:
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        parent_dir.mkdir(parents=True, exist_ok=True)
        _remove_path(stage)
        _remove_path(backup)
        _copy_skill_manifest(source, stage, deadline_mono=deadline_mono)
        if not force and target_path.is_dir():
            # Local edits and files from a previous release are indistinguishable.
            keep_archive = any(
                not (target_path / rel).is_file() or (target_path / rel).read_bytes() != (stage / rel).read_bytes()
                for rel in SKILL_FILES
            )
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        if target_path.exists() or target_path.is_symlink():
            _replace_path(target_path, backup, deadline_mono)
            backups.append(backup)
        _replace_path(stage, target_path, deadline_mono)
        installed.append(target_path)
    except protocol.OpError:
        try:
            _remove_path(stage)
        except OSError:
            pass
        raise
    except OSError as exc:
        errors = [f"Cannot install the skill: {exc}"]
        errors.extend(_rollback(staged, installed, backups))
        raise protocol.OpError(protocol.OPERATION_FAILED, ". ".join(errors)) from None

    warnings = _clean_backups(
        staged, backups, parent_dir / f".skill-{token}.tar", label="Skill", keep_archive=keep_archive,
        deadline_mono=deadline_mono,
    )
    files = sorted(
        path.relative_to(target_path).as_posix()
        for path in target_path.rglob("*")
        if path.is_file()
    )
    return {
        "installed": True,
        "skill": SKILL_NAME,
        "path": str(target_path),
        "files": files,
        "cli_release": __version__,
        **({"warnings": warnings} if warnings else {}),
    }


def _bridge_files_changed(previous: Path, installed: Path) -> bool:
    """Only discard an old Bridge when the new installation contains its files unchanged."""
    if previous.is_symlink() or installed.is_symlink():
        return True
    if previous.is_dir():
        if previous.name == "__pycache__":
            return any(child.is_symlink() or not child.is_file() or child.suffix != ".pyc"
                       for child in previous.iterdir())
        return not installed.is_dir() or any(
            _bridge_files_changed(child, installed / child.name) for child in previous.iterdir()
        )
    return (not previous.is_file() or not installed.is_file()
            or previous.stat().st_size != installed.stat().st_size
            or previous.read_bytes() != installed.read_bytes())


def _clean_backups(staged, backups, archive, *, label: str = "Bridge", keep_archive: bool | None = None,
                   deadline_mono: float | None = None):
    if not backups:
        return []
    backup_list = ", ".join(str(b) for b in backups)
    if deadline_mono is not None and deadline_mono <= protocol.monotonic():
        return [f"{label} installed. Kept original backups because the timeout expired before cleanup: {backup_list}"]
    # Recursive deletion can fail after some files have already gone.
    try:
        if keep_archive is None:
            # Compare the actual swapped-out files. An earlier check can miss
            # changes made while the new Bridge is being staged.
            keep_archive = any(_bridge_files_changed(backup, target)
                               for _, target, backup in staged if backup in backups)
        with tarfile.open(archive, "x") as bundle:
            for _, target, backup in staged:
                if backup in backups:
                    bundle.add(backup, arcname=target.name)
    except (OSError, tarfile.TarError) as exc:
        return [f"{label} installed. Kept original backups ({backup_list}) because {archive} could not be created: {exc}"]

    warnings = []
    for backup in backups:
        try:
            _remove_path(backup)
        except OSError as exc:
            warnings.append(f"{label} installed. Could not remove {backup}: {exc}. Full backup: {archive}")
    if keep_archive and not warnings:
        return [f"{label} installed. Previous files differed from this release and were saved to {archive}"]
    if not warnings:
        try:
            archive.unlink()
        except OSError as exc:
            warnings.append(f"{label} installed. Could not remove backup {archive}: {exc}")
    return warnings


def _rollback(staged, installed, backups):
    errors = []
    for stage, target, backup in reversed(staged):
        try:
            # Move the new version aside so cleanup failures cannot block restoration.
            if target in installed:
                _replace_path(target, stage)
            if backup in backups:
                _replace_path(backup, target)
        except OSError as exc:
            hint = f" (backup still at {backup})" if backup in backups and (backup.exists() or backup.is_symlink()) else ""
            errors.append(f"Cannot restore {target}: {exc}{hint}")
        try:
            _remove_path(stage)
        except OSError as exc:
            errors.append(f"Cannot remove {stage}: {exc}")
    return errors
