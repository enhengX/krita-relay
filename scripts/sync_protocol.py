"""Generate or verify the dependency-free bridge wire contract from its source."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "cli/src/krita_relay/contract/wire/protocol.py"
TARGET = ROOT / "bridge/krita_relay_bridge/protocol.py"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Sync bridge/krita_relay_bridge/protocol.py from cli/src/krita_relay/contract/wire/protocol.py.")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if the bridge copy differs from the contract source")
    args = parser.parse_args(argv)
    if not SOURCE.is_file():
        print(f"error: missing contract source: {SOURCE}", file=sys.stderr)
        return 1
    source_bytes = SOURCE.read_bytes()
    if args.check:
        if not TARGET.is_file() or TARGET.read_bytes() != source_bytes:
            print("protocol.py is out of sync; run scripts/sync_protocol.py", file=sys.stderr)
            return 1
        return 0
    TARGET.write_bytes(source_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
