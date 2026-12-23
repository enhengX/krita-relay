"""Windows-specific path, ACL and named pipe contracts."""
import json
import os
import time

import pytest
from pydantic import ValidationError

from krita_relay import doctor, installer, paths
from krita_relay.contract.registry.catalog import lookup
from krita_relay.contract.wire import protocol
from krita_relay.ops_client import ClientError, OpsClient

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def test_default_paths_and_wire_clock(tmp_path, monkeypatch):
    for name in ("KRITA_RELAY_CONFIG_DIR", "KRITA_RELAY_CACHE_DIR", "KRITA_RELAY_PYKRITA_DIR"):
        monkeypatch.delenv(name, raising=False)
    roaming, local = tmp_path / "漫游 配置", tmp_path / "Local"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert installer.pykrita_dir() == roaming / "krita/pykrita"
    assert protocol.discovery_path() == roaming / "krita-relay/bridge.json"
    assert paths.cache_dir() == local / "krita-relay/cache"
    assert paths.log_dir() == local / "krita-relay/logs"
    assert protocol.monotonic is time.perf_counter


def test_private_path_checks_token_owner_and_acl_independently(tmp_path, monkeypatch):
    import ntsecuritycon
    import win32security as security
    from krita_relay import windows

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    info = security.GetFileSecurity(
        str(private), security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
    user, _ = windows._token_sids()
    admins = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None)
    users = security.CreateWellKnownSid(security.WinBuiltinUsersSid, None)
    # Exercise elevated and regular tokens without changing the on-disk ACL.
    monkeypatch.setattr(security, "GetFileSecurity", lambda *_: info)
    info.SetSecurityDescriptorOwner(admins, False)
    monkeypatch.setattr(windows, "_token_sids", lambda: (user, user))
    with pytest.raises(PermissionError, match="ownership"):
        windows.check_private_path(private)
    monkeypatch.setattr(windows, "_token_sids", lambda: (user, admins))
    windows.check_private_path(private)
    info.SetSecurityDescriptorOwner(users, False)
    monkeypatch.setattr(windows, "_token_sids", lambda: (user, users))
    with pytest.raises(PermissionError, match="ownership"):
        windows.check_private_path(private)

    info.SetSecurityDescriptorOwner(admins, False)
    monkeypatch.setattr(windows, "_token_sids", lambda: (user, admins))
    acl = info.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAce(security.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ, users)
    info.SetSecurityDescriptorDacl(True, acl, False)
    with pytest.raises(PermissionError, match="private permissions"):
        windows.check_private_path(private)


@pytest.mark.parametrize("command", [("file", "+open"), ("file", "+export"), ("layer", "+import")])
def test_paths_must_include_a_drive_or_unc_share(command):
    model = lookup(*command).model
    for path in (r"C:\项目 文件\照片.png", "D:/data/image.png", r"\\host\share\照片.png"):
        assert model.model_validate({"path": path}).path == path
    for path in (r"C:image.png", r"\image.png", "/image.png", "C:/foo\0.png"):
        with pytest.raises(ValidationError):
            model.model_validate({"path": path})


@pytest.mark.parametrize("address", [
    r"\\server\pipe\krita-relay-user", r"\\.\pipe\other", r"\\.\pipe\krita-relay-user\sub",
    r"C:\Windows\file", "krita-relay-user", None,
])
def test_discovery_rejects_non_local_or_invalid_pipes(tmp_path, monkeypatch, address):
    import win32file

    discovery = tmp_path / "bridge.json"
    discovery.write_text(json.dumps({"address": address}), encoding="utf-8")
    monkeypatch.setattr(win32file, "CreateFile", lambda *a: pytest.fail("unsafe pipe address"))
    with OpsClient("test", protocol.monotonic() + 2, discovery=discovery) as client:
        with pytest.raises(ClientError) as error:
            client.call("doc.crop")
    assert error.value.code == protocol.KRITA_NOT_CONNECTED
    assert not error.value.business_sent


def test_doctor_and_cache_creation_reject_junctions(tmp_path, runtime_env):
    import _winapi

    target = tmp_path / "external"
    target.mkdir(mode=0o700)
    cache = protocol.cache_dir()
    cache.mkdir(mode=0o700)
    junction = cache / "views"
    _winapi.CreateJunction(str(target), str(junction))
    try:
        with pytest.raises(protocol.OpError, match="reparse point"):
            doctor.check_permissions()
        with pytest.raises(PermissionError, match="reparse point"):
            paths.prepare_paths()
        assert not list(target.iterdir())
    finally:
        junction.rmdir()
