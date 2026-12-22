"""Print the same CLI envelope as the installed CLI (defaults to 'status')."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cli" / "src"))
sys.path.insert(0, str(ROOT))
from krita_relay.app import main as cli_main


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw in (["-h"], ["--help"]):
        parser = argparse.ArgumentParser(description="Run a read-only or general CLI check from the source checkout.")
        parser.add_argument("cli_args", nargs="*", help="Arguments passed to krita-relay (default: status)")
        parser.parse_args(raw)
        return 0
    if raw and raw[0] == "--":
        raw = raw[1:]
    return cli_main(raw or ["status"])


if __name__ == "__main__":
    raise SystemExit(main())
