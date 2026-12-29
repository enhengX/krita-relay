"""Connectivity and required filesystem permission gates."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

from krita_relay.contract.wire import protocol
from .version import __version__


def _permission_error(path: Path, expected: int):
    if sys.platform == "win32":
        from .windows import check_private_path
        try:
            check_private_path(path)
        except OSError as exc:
            raise protocol.OpError(protocol.OPERATION_FAILED, f"Cannot confirm required permissions: {exc}") from None
        return
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Unexpected symlink in private path: {path}")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != expected:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Required permissions for {path} are {expected:04o} and current-user ownership")


def check_permissions():
    directories = (protocol.config_dir(), protocol.cache_dir(),
                   *(protocol.cache_dir() / name for name in ("views", "pixels", "run", "snapshots")))
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        _permission_error(directory, 0o700)
    for root in (protocol.config_dir(), protocol.cache_dir()):
        for path in root.rglob("*"):
            if path.is_symlink():
                _permission_error(path, 0o600)
            elif path.is_dir():
                _permission_error(path, 0o700)
            else:
                _permission_error(path, 0o600)
    try:
        address = json.loads(protocol.discovery_path().read_text("utf-8"))["address"]
    except (OSError, ValueError, KeyError, TypeError):
        address = protocol.socket_address()
    if not isinstance(address, str):
        address = protocol.socket_address()
    if sys.platform != "win32" and (Path(address).exists() or Path(address).is_symlink()):
        _permission_error(Path(address), 0o600)


def doctor(*, request_id: str, deadline_mono: float, config: dict):
    from .ops_client import OpsClient
    from .paths import gc_pixels, gc_snapshots, gc_views
    try:
        check_permissions()
    except OSError as exc:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Cannot confirm required permissions: {exc}") from None
    gc_views(config)
    gc_pixels()
    gc_snapshots()
    warnings = []
    try:
        with OpsClient(request_id, deadline_mono) as client:
            status = client.call("status", {"include_capabilities": True})
            hello = client.plugin_info or {}
    except protocol.OpError as exc:
        if exc.code == protocol.BUSY and (exc.details or {}).get("reason") == "modal_open":
            from . import envelope

            raise envelope.DetailedOpError(
                protocol.BUSY,
                "Krita is blocked by an open modal dialog. Close the dialog in Krita and rerun 'krita-relay doctor'.",
                details={
                    "cli_release": __version__,
                    "protocol_version": protocol.PROTOCOL_VERSION,
                    "permissions": "ok",
                    "config_dir": str(protocol.config_dir()),
                    "cache_dir": str(protocol.cache_dir()),
                    "bridge_connected": True,
                    "modal_open": True,
                    "reason": "modal_open",
                    "next_step": "Close the open modal dialog in Krita, then rerun 'krita-relay doctor'",
                },
            ) from None
        if exc.code not in (protocol.KRITA_NOT_CONNECTED, protocol.PROTOCOL_MISMATCH):
            raise
        from . import envelope, installer

        try:
            bridge_install = installer.inspect_installed_bridge()
        except (protocol.OpError, OSError) as inspect_exc:
            bridge_install = {
                "installed": None,
                "partial": False,
                "broken_symlink": False,
                "invalid_type": False,
                "path": None,
                "plugin_version": None,
                "protocol_version": None,
                "symlink": False,
                "error": str(inspect_exc),
            }
        message, next_step = _connection_guidance(exc.code, bridge_install, exc.message)
        details = {
            "cli_release": __version__,
            "protocol_version": protocol.PROTOCOL_VERSION,
            "permissions": "ok",
            "config_dir": str(protocol.config_dir()),
            "cache_dir": str(protocol.cache_dir()),
            "bridge_connected": False,
            "bridge_install": bridge_install,
            "next_step": next_step,
        }
        if exc.code == protocol.PROTOCOL_MISMATCH:
            details["bridge_error"] = exc.message
        raise envelope.DetailedOpError(exc.code, message, details=details) from None
    plugin_version = hello.get("plugin_version", status.get("plugin_version"))
    if plugin_version != __version__:
        warnings.append(f"Plugin release {plugin_version} differs from CLI release {__version__}; protocol remains compatible")
    protocol.remaining(deadline_mono)
    result = {"cli_release": __version__, "plugin_version": plugin_version,
              "protocol_version": protocol.PROTOCOL_VERSION, "bridge_connected": True,
              "config_dir": str(protocol.config_dir()), "cache_dir": str(protocol.cache_dir()),
              "permissions": "ok", "bridge": status, "warnings": warnings}
    if "modal_open" in status:
        result["modal_open"] = bool(status["modal_open"])
        if result["modal_open"]:
            warnings.append("A modal dialog is open in Krita; close it before running write commands")
    if "host_capabilities" in status:
        caps = status["host_capabilities"]
        result["host_capabilities"] = caps
        missing = caps.get("missing") if isinstance(caps, dict) else None
        if isinstance(missing, list) and missing and all(isinstance(item, str) for item in missing):
            warnings.append(f"Missing Krita host capabilities: {', '.join(missing)}")
    return result


def _connection_guidance(code: str, bridge_install: dict, original_message: str) -> tuple[str, str]:
    path = bridge_install["path"]
    installed_version = bridge_install["plugin_version"]
    installed_protocol = bridge_install["protocol_version"]
    if bridge_install.get("error"):
        next_step = (
            "Check permissions for the Krita pykrita directory, reinstall with 'krita-relay bridge install' if needed, and restart Krita"
        )
        return (
            f"{original_message} Could not inspect Bridge directory ({bridge_install['error']}).",
            next_step,
        )
    if code == protocol.PROTOCOL_MISMATCH:
        if (
            bridge_install["installed"] is True
            and installed_version == __version__
            and installed_protocol == protocol.PROTOCOL_VERSION
        ):
            return (
                f"{original_message} Matching Bridge {__version__} (protocol {protocol.PROTOCOL_VERSION}) "
                f"is installed at {path}; restart Krita.",
                "Restart Krita so it loads the installed matching Bridge",
            )
        return (
            f"{original_message} Run 'krita-relay bridge install' and restart Krita.",
            "Run 'krita-relay bridge install' and restart Krita",
        )
    if bridge_install["broken_symlink"]:
        return (
            f"Cannot connect to Krita. Bridge symlink in {path} is broken; run 'krita-relay bridge install' "
            "or 'scripts/dev_install_bridge.py', then restart Krita.",
            "Run 'krita-relay bridge install' or 'scripts/dev_install_bridge.py', then restart Krita",
        )
    if bridge_install["invalid_type"]:
        return (
            f"Cannot connect to Krita. Unexpected file or directory type at Bridge path in {path}; "
            "inspect or remove it, then run 'krita-relay bridge install' and restart Krita.",
            "Inspect or remove the unexpected Bridge path entry, then run 'krita-relay bridge install' and restart Krita",
        )
    if bridge_install["partial"]:
        return (
            f"Cannot connect to Krita. Bridge installation in {path} is incomplete; run 'krita-relay bridge install', "
            "enable KritaRelay Bridge in Python Plugin Manager, and restart Krita.",
            "Run 'krita-relay bridge install', enable KritaRelay Bridge in Krita's Python Plugin Manager, and restart Krita",
        )
    if not bridge_install["installed"]:
        return (
            f"Cannot connect to Krita. Bridge is not installed in {path}; run 'krita-relay bridge install', "
            "enable KritaRelay Bridge in Python Plugin Manager, and restart Krita.",
            "Run 'krita-relay bridge install', enable KritaRelay Bridge in Krita's Python Plugin Manager, and restart Krita",
        )
    if (installed_version and installed_version != __version__) or (
        installed_protocol is not None and installed_protocol != protocol.PROTOCOL_VERSION
    ):
        return (
            f"Cannot connect to Krita. Installed Bridge {installed_version or 'unknown'} "
            f"(protocol {installed_protocol}) in {path} differs from CLI {__version__} "
            f"(protocol {protocol.PROTOCOL_VERSION}); run 'krita-relay bridge install' and restart Krita.",
            "Run 'krita-relay bridge install', ensure KritaRelay Bridge is enabled in Krita, and restart Krita",
        )
    return (
        f"Cannot connect to Krita. Bridge {installed_version or 'unknown'} is installed at {path}. "
        "Start Krita, enable KritaRelay Bridge in Python Plugin Manager, and restart Krita.",
        "Start Krita, enable KritaRelay Bridge in Python Plugin Manager, and restart Krita",
    )
