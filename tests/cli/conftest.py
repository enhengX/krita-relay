import pytest

from krita_relay.contract.wire import protocol
from krita_relay.config import load_config


@pytest.fixture(autouse=True, scope="session")
def qt_for_bridge_peers(qapp):
    """Create QApplication on the main thread before any test starts a Qt peer."""


@pytest.fixture
def runtime_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("KRITA_RELAY_PYKRITA_DIR", str(tmp_path / "pykrita"))
    protocol.config_dir().mkdir(mode=0o700)
    return load_config()
