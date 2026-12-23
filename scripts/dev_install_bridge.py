"""Install this checkout's Bridge using copies on Windows and links elsewhere."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cli" / "src"))
sys.path.insert(0, str(ROOT))
from krita_relay.contract.wire import protocol
from krita_relay.installer import NAMES, _clean_backups, _rollback, pykrita_dir


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _validate_target(destination: Path, sources: list[tuple[str, Path]]) -> str | None:
    bridge_root = (ROOT / "bridge").resolve()
    if destination.exists():
        if _same_file(destination, bridge_root):
            return f"destination {destination} resolves to the bridge source directory"
        for candidate in (destination, destination.resolve()):
            for ancestor in (candidate, *candidate.parents):
                for _, source in sources:
                    if _same_file(ancestor, source):
                        return f"destination {destination} overlaps bridge source {source}"
    for name, source in sources:
        target = destination / name
        if target.exists() and not target.is_symlink():
            for ancestor in (source, *source.parents):
                if _same_file(target, ancestor):
                    return f"target {target} overlaps bridge source {source}"
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install this checkout's Bridge in Krita's pykrita directory.")
    parser.parse_args(argv)
    sources = [(name, (ROOT / "bridge" / name).resolve()) for name in NAMES]
    missing = [str(src) for _, src in sources if not src.exists()]
    if missing:
        print(f"error: missing bridge source(s): {', '.join(missing)}", file=sys.stderr)
        return 1
    try:
        destination = pykrita_dir()
    except protocol.OpError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    overlap = _validate_target(destination, sources)
    if overlap is not None:
        print(f"error: refusing to link bridge: {overlap}", file=sys.stderr)
        return 1
    token = uuid.uuid4().hex[:8]
    staged: list[tuple[Path, Path, Path]] = []
    backups: list[Path] = []
    installed: list[Path] = []
    try:
        destination.mkdir(parents=True, exist_ok=True)
        for name, source in sources:
            target = destination / name
            if target.is_symlink() and target.exists() and _same_file(target, source):
                continue
            stage = destination / f".{name}.stage-{token}"
            backup = destination / f".{name}.bak-{token}"
            if stage.is_symlink() or stage.is_file():
                stage.unlink(missing_ok=True)
            elif stage.is_dir():
                shutil.rmtree(stage)
            if os.name == "nt":
                if source.is_dir():
                    shutil.copytree(source, stage, ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    shutil.copy2(source, stage)
            else:
                stage.symlink_to(source, target_is_directory=source.is_dir())
            staged.append((stage, target, backup))
        for stage, target, backup in staged:
            if target.exists() or target.is_symlink():
                os.replace(target, backup)
                backups.append(backup)
            os.replace(stage, target)
            installed.append(target)
    except OSError as exc:
        errors = [f"error: cannot link bridge into {destination}: {exc}"]
        errors.extend(_rollback(staged, installed, backups))
        print(". ".join(errors), file=sys.stderr)
        return 1
    for warning in _clean_backups(staged, backups, destination / f".bridge-dev-{token}.tar", label="Bridge link"):
        print(f"warning: {warning}", file=sys.stderr)
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
