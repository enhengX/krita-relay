from __future__ import annotations

import os
import shutil
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from krita_relay.contract.wire import protocol
from krita_relay.contract.wire.protocol import cache_dir, config_dir

PENDING_VIEW_TTL_SECONDS = 24 * 60 * 60
PIXEL_TTL_SECONDS = 24 * 60 * 60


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
    for directory in (config_dir(), cache_dir(), *(cache_dir() / n for n in ("views", "pixels", "run"))):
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
