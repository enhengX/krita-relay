"""Check the lightweight Bridge helpers without loading the test runner's imports."""
from pathlib import Path
import subprocess
import sys

import krita_relay


def test_bridge_helpers_defer_transport_and_pixel_dependencies():
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from krita_relay import domain_helpers, ops_client, paths
assert domain_helpers.resolve_ref_rect(None, {}, {"coord_space": "doc"}) == (None, {})
assert domain_helpers.resolve_ref_rect_from_info({}, {"coord_space": "doc"}) is None
unexpected = {"socket", "tempfile", "hashlib", "krita_relay.imaging.coords"} & sys.modules.keys()
assert not unexpected, unexpected
"""
    root = Path(krita_relay.__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, str(root)], check=True)
