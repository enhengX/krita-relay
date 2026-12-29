import builtins
import sys
import logging
from pathlib import Path
import tempfile
import uuid
from types import SimpleNamespace

import pytest

from krita_relay_bridge import config, plugin
from tests.plugin.transport_helpers import connect, handshake, message, pump, receive


@pytest.fixture
def private_config(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="krita-relay-cfg-", dir=None if sys.platform == "win32" else "/tmp") as short:
        monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", short)
        yield Path(short) / "config.toml"


@pytest.mark.parametrize("old_python", [False, True], ids=["tomllib", "without-tomllib"])
def test_bridge_queue_limit_config_default_and_validation(private_config, monkeypatch, old_python):
    if old_python:
        original_import = builtins.__import__
        def no_tomllib(name, *args, **kwargs):
            if name == "tomllib":
                raise ImportError("Krita embeds an older Python")
            return original_import(name, *args, **kwargs)
        monkeypatch.setattr(builtins, "__import__", no_tomllib)
    assert config.bridge_queue_limit() == 8
    private_config.write_text("[canvas]\nview_max_size = 1024\n")
    assert config.bridge_queue_limit() == 8
    private_config.write_text("[request] # startup settings\nbridge_queue_limit = 1_024 # queue capacity\n")
    assert config.bridge_queue_limit() == 1024
    for value in ("0", "-1", "true", "1.5", '"2"'):
        private_config.write_text("[request]\nbridge_queue_limit = " + value)
        with pytest.raises(ValueError, match="positive"):
            config.bridge_queue_limit()


@pytest.mark.parametrize("source", [
    'request = {bridge_queue_limit = 3}',
    'request.bridge_queue_limit = 3',
    '["request"]\n"bridge_queue_limit" = 3',
    '[ request ]\nbridge_queue_limit = 3',
    '[request]\nbridge_queue_limit = 0x03',
    r'[request]' + '\n' + r'"\u0062ridge_queue_limit" = 3',
])
def test_old_python_rejects_unsupported_relevant_toml_instead_of_default(private_config, monkeypatch, source):
    original_import = builtins.__import__
    def no_tomllib(name, *args, **kwargs):
        if name == "tomllib":
            raise ImportError("Krita embeds an older Python")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_tomllib)
    private_config.write_text(source)
    with pytest.raises(ValueError, match="no tomllib"):
        config.bridge_queue_limit()


def test_modern_python_accepts_full_toml(private_config):
    private_config.write_text('request = {bridge_queue_limit = 0x03}')
    assert config.bridge_queue_limit() == 3


def test_register_wires_configured_capacity_into_real_transport(private_config, monkeypatch, qapp):
    from krita_relay_bridge import ops, protocol
    if sys.platform == "win32":
        address = "\\\\.\\pipe\\krita-relay-" + uuid.uuid4().hex
        monkeypatch.setattr(protocol, "socket_address", lambda: address)
    private_config.write_text("[request]\nbridge_queue_limit = 1\n")
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(private_config.parent / "cache"))
    clients, calls, replies = [], [], []
    class Closing:
        def connect(self, callback):
            self.callback = callback
    notifier = SimpleNamespace(setActive=lambda active: None, applicationClosing=Closing())
    app = SimpleNamespace(addExtension=lambda extension: None, notifier=lambda: notifier,
                          documents=lambda: [], windows=lambda: [])
    class Extension:
        def __init__(self, app):
            pass
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Extension=Extension, Krita=SimpleNamespace(instance=lambda: app)))
    monkeypatch.setattr(plugin, "_REFS", None)
    from krita_relay_bridge import logging_setup
    monkeypatch.setattr(logging_setup, "setup_logging", lambda: logging.getLogger("test-plugin-config"))
    def blocker(_):
        clients[1].sendall(message("queued", "doc.info"))
        pump(qapp, lambda: len(transport._queue._pending) == 1)
        clients[2].sendall(message("target", "doc.crop"))
        replies.extend(receive(qapp, clients[2]))
        return {}
    monkeypatch.setattr(ops, "build_ops", lambda ctx: {
        "hello": lambda _: {"protocol_version": protocol.PROTOCOL_VERSION},
        "status": blocker,
        "doc.info": lambda _: {},
        "doc.crop": lambda _, *, deadline_mono: calls.append("target"),
    })
    # The custom handlers are test libkis substitutes; startup, queue capacity,
    # transport and BUSY delivery all execute the product register wiring.
    plugin.register()
    transport = plugin._REFS[0]
    try:
        assert transport._queue._limit == 1
        for _ in range(3):
            clients.append(connect(transport))
            handshake(qapp, clients[-1])
        clients[0].sendall(message("block", "status"))
        assert receive(qapp, clients[0])[0]["ok"]
        assert replies[0]["error"]["code"] == "BUSY"
        assert calls == []
    finally:
        for client in clients:
            client.close()
        transport.stop()
        if plugin._REFS and len(plugin._REFS) > 3:
            plugin._REFS[3].close()
        monkeypatch.setattr(plugin, "_REFS", None)
