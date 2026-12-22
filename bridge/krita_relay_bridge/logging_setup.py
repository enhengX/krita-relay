"""Bridge file logging with per-startup rotation and private permissions."""
from __future__ import annotations

import contextlib
import logging
import os
import sys
import time
from pathlib import Path


def log_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "krita-relay"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "krita-relay" / "logs"
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state) / "krita-relay" / "logs"


def setup_logging(directory: Path | None = None, keep: int = 10) -> logging.Logger:
    directory = directory or log_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        directory.chmod(0o700)
    path = directory / f"krita_relay_bridge_{time.strftime('%Y-%m-%d_%H-%M-%S')}_{os.getpid()}.log"
    if sys.platform != "win32":
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("krita_relay_bridge")
    for previous in list(logger.handlers):
        logger.removeHandler(previous)
        with contextlib.suppress(OSError):
            previous.close()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    for old in sorted(directory.glob("krita_relay_bridge_*.log"))[:-keep]:
        with contextlib.suppress(OSError):
            old.unlink()
    return logger
