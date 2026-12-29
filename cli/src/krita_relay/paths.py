from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from krita_relay.contract.wire import protocol
from krita_relay.contract.wire.protocol import cache_dir, config_dir

PENDING_VIEW_TTL_SECONDS = 24 * 60 * 60
PIXEL_TTL_SECONDS = 24 * 60 * 60
SNAPSHOT_TTL_SECONDS = 10 * 60
SNAPSHOT_MAX_COUNT = 4
SNAPSHOT_MAX_BYTES = 256 * 1024 * 1024
PENDING_SNAPSHOT_TTL_SECONDS = 24 * 60 * 60
_SNAPSHOT_FILE_RE = re.compile(r"^snap-([0-9a-f]{32})\.(json|bin)$")
_PENDING_SNAPSHOT_RE = re.compile(r"^\.pending-snap-([0-9a-f]{32})\.(json|bin)$")


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform == "win32":
        from .windows import check_private_path
        check_private_path(path)
    else:
        path.chmod(0o700)
    return path


def private_file(path: Path) -> Path:
    if sys.platform == "win32":
        from .windows import check_private_path
        check_private_path(path)
    else:
        path.chmod(0o600)
    return path


def prepare_paths():
    for directory in (config_dir(), cache_dir(), *(cache_dir() / n for n in ("views", "pixels", "run", "snapshots"))):
        ensure_private_dir(directory)


def log_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "krita-relay"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "krita-relay" / "logs"
    return Path.home() / ".local" / "state" / "krita-relay" / "logs"


def gc_views(config: dict, *, now: float | None = None, reserve: int = 0):
    directory = cache_dir() / "views"
    if not directory.is_dir():
        return
    settings = config["canvas"]
    timestamp = time.time() if now is None else now
    for path in directory.glob(".pending-*.png"):
        with suppress(FileNotFoundError):
            if timestamp - path.stat().st_mtime > PENDING_VIEW_TTL_SECONDS:
                path.unlink()
    entries = []
    for path in directory.glob("*.png"):
        if path.name.startswith("."):
            continue
        with suppress(FileNotFoundError):
            entries.append((path, path.stat().st_mtime))
    entries.sort(key=lambda item: item[1], reverse=True)
    for index, (path, mtime) in enumerate(entries):
        if timestamp - mtime > settings["view_ttl_seconds"] or index >= settings["view_max_files"] - reserve:
            path.unlink(missing_ok=True)


def gc_pixels(*, now: float | None = None, exclude=()):
    directory = cache_dir() / "pixels"
    timestamp = time.time() if now is None else now
    for pattern in ("req-*", "px-*.bin"):
        for path in directory.glob(pattern):
            with suppress(FileNotFoundError):
                if path not in exclude and timestamp - path.lstat().st_mtime > PIXEL_TTL_SECONDS:
                    if pattern == "req-*" and path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                    else:
                        path.unlink()


def _unlink_pair(directory: Path, snapshot_id: str) -> None:
    for ext in ("json", "bin"):
        with suppress(OSError):
            (directory / f"snap-{snapshot_id}.{ext}").unlink(missing_ok=True)


def gc_snapshots(*, now: float | None = None, reserve_count: int = 0, reserve_bytes: int = 0):
    directory = cache_dir() / "snapshots"
    try:
        dir_info = directory.lstat()
    except OSError:
        return
    if not stat.S_ISDIR(dir_info.st_mode):
        return
    if sys.platform == "win32" and (
        getattr(dir_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    ):
        return
    timestamp = time.time() if now is None else now
    groups: dict[str, dict[str, tuple[Path, os.stat_result]]] = {}
    pending_ids: set[str] = set()
    for path in list(directory.iterdir()):
        name = path.name
        try:
            info = path.lstat()
        except FileNotFoundError:
            pmatch = _PENDING_SNAPSHOT_RE.fullmatch(name)
            if pmatch is not None:
                pending_ids.add(pmatch.group(1))
            continue
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode):
            with suppress(OSError):
                path.unlink(missing_ok=True)
            continue
        if name.startswith(".pending-snap-"):
            if stat.S_ISREG(info.st_mode):
                if timestamp - info.st_mtime > PENDING_SNAPSHOT_TTL_SECONDS:
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
                else:
                    pmatch = _PENDING_SNAPSHOT_RE.fullmatch(name)
                    if pmatch is not None:
                        pending_ids.add(pmatch.group(1))
            continue
        if not name.startswith("snap-"):
            continue
        match = _SNAPSHOT_FILE_RE.fullmatch(name)
        if match is None or not stat.S_ISREG(info.st_mode):
            with suppress(OSError):
                path.unlink(missing_ok=True)
            continue
        groups.setdefault(match.group(1), {})[match.group(2)] = (path, info)

    valid = []
    for snapshot_id, files in groups.items():
        if set(files) != {"json", "bin"}:
            if snapshot_id not in pending_ids:
                missing_ext = "bin" if "json" in files else "json"
                if not (directory / f"snap-{snapshot_id}.{missing_ext}").exists():
                    for orphan_path, _ in files.values():
                        with suppress(OSError):
                            orphan_path.unlink(missing_ok=True)
            continue
        json_path, json_info = files["json"]
        _, bin_info = files["bin"]
        try:
            if json_info.st_size > 65536:
                raise ValueError("snapshot metadata too large")
            record = json.loads(json_path.read_text("utf-8"))
            if not isinstance(record, dict):
                raise ValueError("invalid snapshot metadata")
            created_at = record["created_at"]
            expires_at = record["expires_at"]
            byte_size = record["byte_size"]
            if (record.get("snapshot_id") != snapshot_id
                    or isinstance(created_at, bool) or not isinstance(created_at, (int, float))
                    or not math.isfinite(created_at)
                    or isinstance(expires_at, bool) or not isinstance(expires_at, (int, float))
                    or not math.isfinite(expires_at)
                    or type(byte_size) is not int or byte_size <= 0
                    or bin_info.st_size != byte_size
                    or timestamp >= expires_at
                    or timestamp - created_at > SNAPSHOT_TTL_SECONDS):
                raise ValueError("invalid or expired snapshot metadata")
        except (OSError, ValueError, KeyError, TypeError):
            _unlink_pair(directory, snapshot_id)
            continue
        valid.append((float(created_at), json_info.st_mtime, snapshot_id, byte_size))

    valid.sort(reverse=True)
    max_count = max(0, SNAPSHOT_MAX_COUNT - reserve_count)
    max_bytes = max(0, SNAPSHOT_MAX_BYTES - reserve_bytes)
    kept_count = 0
    kept_bytes = 0
    for _, _, snapshot_id, byte_size in valid:
        if kept_count < max_count and kept_bytes + byte_size <= max_bytes:
            kept_count += 1
            kept_bytes += byte_size
        else:
            _unlink_pair(directory, snapshot_id)


class PixelCleanupError(protocol.OpError):
    """The exchange finished but its private cache could not be removed."""


@contextmanager
def pixel_exchange():
    import tempfile

    prepare_paths()
    directory = Path(tempfile.mkdtemp(prefix="req-", dir=cache_dir() / "pixels"))
    paths = []
    completed = False
    try:
        for _ in range(2):
            fd, name = tempfile.mkstemp(prefix="px-", suffix=".bin", dir=directory)
            os.close(fd)
            paths.append(Path(name))
        gc_pixels(exclude=(directory,))
        yield tuple(paths)
        completed = True
    finally:
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            pass
        except OSError:
            # Keep an in-flight write error intact. gc_pixels can reclaim stale directories.
            if completed:
                raise PixelCleanupError(protocol.OPERATION_FAILED,
                                        "Could not clean up the private pixel cache") from None
