import errno
import json
import os
from pathlib import Path
import tarfile

import pytest
from krita_relay.contract.wire import protocol
from krita_relay.app import main
from krita_relay import installer
from krita_relay.version import __version__
from socket_bridge import socket_bridge


OLD_BRIDGE_VERSION = "0.1.0"


def invoke(capsys, argv):
    code = main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def doctor_peer(config, *, protocol_version=1, plugin_version=__version__):
    def handler(request, _):
        return {"protocol_version": protocol_version, "plugin_version": plugin_version}
    return socket_bridge(protocol.config_dir(), handler)


def make_public(path):
    if os.name != "nt":
        path.chmod(0o755)
        return
    import win32security as security
    import ntsecuritycon

    info = security.GetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION)
    acl = info.GetSecurityDescriptorDacl()
    everyone = security.CreateWellKnownSid(security.WinWorldSid, None)
    acl.AddAccessAllowedAce(security.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ, everyone)
    info.SetSecurityDescriptorDacl(True, acl, False)
    security.SetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION, info)


def test_doctor_success_complete_envelope_and_original_budget(runtime_env, capsys):
    with doctor_peer(runtime_env) as (discovery, calls):
        code, result = invoke(capsys, ["doctor"])
    assert code == 0
    assert result == {"ok": True, "domain": "cli", "command": "doctor", "request_id": result["request_id"], "result": {
        "cli_release": __version__, "plugin_version": __version__, "protocol_version": 1,
        "bridge_connected": True, "config_dir": str(protocol.config_dir()), "cache_dir": str(protocol.cache_dir()),
        "permissions": "ok",
        "bridge": {"protocol_version": 1, "plugin_version": __version__}, "warnings": []}}
    assert len({call["deadline_mono"] for call in calls}) == 1


@pytest.mark.parametrize("failure", ["permissions", "protocol", "connection"])
def test_doctor_three_hard_gates_nonzero(runtime_env, capsys, failure):
    if failure == "permissions":
        make_public(protocol.config_dir())
        code, envelope = invoke(capsys, ["doctor"])
        if os.name != "nt":
            assert protocol.config_dir().stat().st_mode & 0o777 == 0o755
        assert "permissions" in envelope["error"]["message"]
    elif failure == "connection":
        code, envelope = invoke(capsys, ["doctor"])
        assert envelope["error"]["code"] == "KRITA_NOT_CONNECTED"
    else:
        with doctor_peer(runtime_env, protocol_version=999) as (discovery, calls):
            code, envelope = invoke(capsys, ["doctor"])
            assert [call["op"] for call in calls] == ["hello"]
        assert envelope["error"]["code"] == "PROTOCOL_MISMATCH"
    assert code != 0 and envelope["ok"] is False
    assert envelope["domain"] == "cli" and envelope["command"] == "doctor"


def test_doctor_marketing_release_mismatch_is_soft_warning(runtime_env, capsys):
    with doctor_peer(runtime_env, plugin_version="0.0.1") as (discovery, _):
        code, envelope = invoke(capsys, ["doctor"])
    assert code == 0
    assert envelope["result"]["warnings"] == [f"Plugin release 0.0.1 differs from CLI release {__version__}; protocol remains compatible"]


def test_management_dry_run_has_no_side_effects(runtime_env, monkeypatch, capsys):
    from krita_relay import doctor
    def unexpected(*args, **kwargs):
        pytest.fail("management side effect during dry-run")
    monkeypatch.setattr(doctor, "doctor", unexpected)
    monkeypatch.setattr(installer, "install_bridge", unexpected)
    monkeypatch.setattr(installer, "install_skill", unexpected)
    for argv, domain, command, expected_params in [
        (["doctor"], "cli", "doctor", {}),
        (["setup"], "cli", "setup", {"target": "agents", "scope": "project", "dest": None, "force": False}),
        (["bridge", "install"], "bridge", "install", {}),
        (["skill", "install"], "skill", "install", {"target": "agents", "scope": "project", "dest": None, "force": False}),
    ]:
        code, envelope = invoke(capsys, [*argv, "--dry-run"])
        assert code == 0
        assert envelope["result"] == {"dry_run": True, "request": {"domain": domain, "command": command, "params": expected_params}}


@pytest.mark.parametrize("argv", [["setup"], ["doctor"], ["bridge", "install"], ["skill", "install"]])
def test_management_commands_do_not_offer_or_accept_document_targets(runtime_env, capsys, argv):
    assert main([*argv, "--help"]) == 0
    help_text = capsys.readouterr().out
    for flag in ("--doc", "--layer"):
        assert flag not in help_text
        code, envelope = invoke(capsys, [*argv, flag, "target", "--dry-run"])
        assert code == 1 and envelope["error"]["code"] == protocol.INVALID_PARAMS


@pytest.mark.parametrize("args", [
    ["--target", "unknown"], ["--target", "claude", "--dest", "skills"],
    ["--doc", "doc"], ["--layer", "layer"],
])
def test_setup_rejects_invalid_options_before_installing(runtime_env, capsys, tmp_path, args):
    code, envelope = invoke(capsys, ["setup", *args])
    assert code == 1 and envelope["error"]["code"] == protocol.INVALID_PARAMS
    assert not (tmp_path / "pykrita").exists()


def test_setup_checks_permissions_before_installing(runtime_env, capsys, tmp_path):
    make_public(protocol.config_dir())
    code, envelope = invoke(capsys, ["setup"])
    assert code == 1 and "permissions" in envelope["error"]["message"]
    assert not (tmp_path / "pykrita").exists()


def write_bridge(root, release, *, protocol_version=protocol.PROTOCOL_VERSION):
    plugin = root / "krita_relay_bridge"
    plugin.mkdir(parents=True, exist_ok=True)
    for name in installer.BRIDGE_REQUIRED_FILES:
        if name == "version.py":
            (plugin / name).write_text(f'PLUGIN_VERSION = "{release}"\n')
        elif name == "protocol.py":
            (plugin / name).write_text(f"PROTOCOL_VERSION = {protocol_version}\n")
        else:
            (plugin / name).write_text("")
    (root / "krita_relay_bridge.desktop").write_text(
        f"[Desktop Entry]\nX-KDE-Library=krita_relay_bridge\nX-KDE-PluginInfo-Version={release}\n"
    )


def bridge_contents(root):
    return {item: (root / item).read_bytes()
            for item in ("krita_relay_bridge/version.py", "krita_relay_bridge.desktop")}


@pytest.fixture
def bridge_install(tmp_path, monkeypatch):
    pkg = tmp_path / "pkg"
    src = pkg / "bridge_resources"
    write_bridge(src, __version__)
    dest = tmp_path / "pykrita"
    monkeypatch.setattr(installer, "pykrita_dir", lambda: dest)
    monkeypatch.setattr(installer.resources, "files", lambda _: pkg)
    return src, dest


@pytest.mark.parametrize("local", ["notes", "nested", "edited", "desktop", "unrelated"])
def test_install_bridge_keeps_and_reports_previous_files(bridge_install, local):
    src, dest = bridge_install
    if local != "unrelated":
        write_bridge(dest, __version__)
    relative = {"nested": "krita_relay_bridge/ops/local.txt",
                "edited": "krita_relay_bridge/plugin.py",
                "desktop": "krita_relay_bridge.desktop"}.get(local, "krita_relay_bridge/local-notes.txt")
    previous = dest / relative
    previous.parent.mkdir(parents=True, exist_ok=True)
    previous.write_bytes(b"local changes")
    result = installer.install_bridge()
    assert result["installed"] and bridge_contents(dest) == bridge_contents(src)
    archive, = dest.glob(".bridge-*.tar")
    assert str(archive) in result["warnings"][0]
    with tarfile.open(archive) as bundle:
        assert bundle.extractfile(relative).read() == b"local changes"
    # A clean reinstall must neither accumulate backups nor delete older ones.
    assert not installer.install_bridge().get("warnings")
    assert list(dest.glob(".bridge-*.tar")) == [archive]


def test_install_bridge_cleans_partial_stage_before_replacement(bridge_install, monkeypatch):
    _, dest = bridge_install
    write_bridge(dest, OLD_BRIDGE_VERSION)
    old = bridge_contents(dest)

    def fail_copy(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", fail_copy)
    with pytest.raises(protocol.OpError, match="disk full"):
        installer.install_bridge()
    assert bridge_contents(dest) == old
    assert {path.name for path in dest.iterdir()} == set(installer.NAMES)


@pytest.mark.parametrize("upgrade", [False, True])
def test_install_bridge_rolls_back_on_second_target_failure(bridge_install, monkeypatch, upgrade):
    _, dest = bridge_install
    if upgrade:
        write_bridge(dest, OLD_BRIDGE_VERSION)
        old = bridge_contents(dest)

    real_replace = os.replace

    def fail_second(src_path, dst_path):
        if ".desktop.stage-" in src_path.name:
            raise OSError("disk full")
        return real_replace(src_path, dst_path)

    monkeypatch.setattr(installer.os, "replace", fail_second)

    with pytest.raises(protocol.OpError) as err:
        installer.install_bridge()
    assert err.value.code == protocol.OPERATION_FAILED
    if upgrade:
        assert bridge_contents(dest) == old
        assert {path.name for path in dest.iterdir()} == set(installer.NAMES)
    else:
        assert not list(dest.iterdir())


@pytest.mark.parametrize("blocked", ["desktop", "directory"])
def test_install_bridge_restores_both_targets_even_when_rollback_cleanup_fails(bridge_install, monkeypatch, blocked):
    _, dest = bridge_install
    write_bridge(dest, OLD_BRIDGE_VERSION)
    old = bridge_contents(dest)
    replace = os.replace

    def fail_second(src, dst):
        if ".desktop.stage-" in src.name:
            raise OSError("disk full")
        replace(src, dst)

    def fail_cleanup(path, **kwargs):
        raise PermissionError(f"{blocked} in use")

    monkeypatch.setattr(os, "replace", fail_second)
    if blocked == "directory":
        monkeypatch.setattr(installer.shutil, "rmtree", fail_cleanup)
    else:
        monkeypatch.setattr(Path, "unlink", fail_cleanup)
    with pytest.raises(protocol.OpError) as err:
        installer.install_bridge()
    assert err.value.code == protocol.OPERATION_FAILED
    assert "disk full" in err.value.message and f"{blocked} in use" in err.value.message
    assert bridge_contents(dest) == old
    leftover, = dest.glob(".*.stage-*")
    assert str(leftover) in err.value.message
    assert not list(dest.glob(".*.bak-*"))


@pytest.mark.parametrize("backup", ["desktop", "directory"])
def test_install_bridge_cleanup_failure_preserves_upgrade_and_allows_retry(bridge_install, monkeypatch, backup):
    src, dest = bridge_install
    write_bridge(dest, OLD_BRIDGE_VERSION)
    old = bridge_contents(dest)
    unlink = os.unlink

    def fail_backup_cleanup(path, **kwargs):
        name = Path(path).name
        if ((backup == "desktop" and ".desktop.bak-" in name)
                or (backup == "directory" and name == "version.py")):
            raise PermissionError(errno.EACCES, "backup in use", str(path))
        unlink(path, **kwargs)

    with monkeypatch.context() as cleanup:
        cleanup.setattr(os, "unlink", fail_backup_cleanup)
        result = installer.install_bridge()
    assert result["installed"] is True
    assert bridge_contents(dest) == bridge_contents(src)
    remaining, = dest.glob(".*.bak-*")
    warning, = result["warnings"]
    assert str(remaining) in warning and "backup in use" in warning
    if backup == "desktop":
        assert remaining.read_bytes() == old["krita_relay_bridge.desktop"]
    else:
        assert (remaining / "version.py").read_bytes() == old["krita_relay_bridge/version.py"]

    write_bridge(src, "0.2.0")
    result = installer.install_bridge()
    assert result["installed"] and "Previous files differed" in result["warnings"][0]
    assert bridge_contents(dest) == bridge_contents(src)
    assert list(dest.glob(".*.bak-*")) == [remaining]



def test_partial_directory_cleanup_retains_recoverable_backup(bridge_install, monkeypatch):
    src, dest = bridge_install
    write_bridge(dest, OLD_BRIDGE_VERSION)
    (dest / installer.NAMES[0] / "plugin.py").write_bytes(b"older code")
    old = {path.relative_to(dest).as_posix(): path.read_bytes() for path in dest.rglob("*") if path.is_file()}

    def partial_cleanup(path):
        (path / "plugin.py").unlink()
        raise PermissionError("backup locked")

    monkeypatch.setattr(installer.shutil, "rmtree", partial_cleanup)
    result = installer.install_bridge()
    assert bridge_contents(dest) == bridge_contents(src)
    archive, = dest.glob("*.tar")
    assert str(archive) in result["warnings"][0]
    with tarfile.open(archive) as bundle:
        for filename, data in old.items():
            assert bundle.extractfile(filename).read() == data


@pytest.mark.parametrize("disk_version,expect_fragment", [
    (None, "krita-relay bridge install"),
    (OLD_BRIDGE_VERSION, "differs from CLI"),
    (__version__, "Python Plugin Manager"),
])
def test_doctor_disconnected_reports_bridge_install_state(runtime_env, capsys, disk_version, expect_fragment):
    pykrita = installer.pykrita_dir()
    if disk_version is not None:
        write_bridge(pykrita, disk_version)
    code, envelope = invoke(capsys, ["doctor"])
    assert code != 0 and envelope["ok"] is False
    error = envelope["error"]
    assert error["code"] == "KRITA_NOT_CONNECTED"
    assert expect_fragment in error["message"]
    details = error["details"]
    assert details["cli_release"] == __version__
    assert details["protocol_version"] == protocol.PROTOCOL_VERSION
    assert details["permissions"] == "ok"
    assert details["bridge_connected"] is False
    assert details["bridge_install"]["installed"] is (disk_version is not None)
    assert details["bridge_install"]["plugin_version"] == disk_version
    assert details["bridge_install"]["path"] == str(pykrita)
    assert details["next_step"]


def test_doctor_protocol_mismatch_with_matching_disk_bridge_suggests_restart(runtime_env, capsys):
    write_bridge(installer.pykrita_dir(), __version__)
    with doctor_peer(runtime_env, protocol_version=999) as (discovery, calls):
        code, envelope = invoke(capsys, ["doctor"])
        assert [call["op"] for call in calls] == ["hello"]
    assert code != 0 and envelope["ok"] is False
    error = envelope["error"]
    assert error["code"] == "PROTOCOL_MISMATCH"
    assert "restart Krita" in error["message"]
    assert "protocol" in error["details"]["bridge_error"].lower()
    assert error["details"]["bridge_install"]["installed"] is True
    assert error["details"]["bridge_install"]["plugin_version"] == __version__
    assert error["details"]["bridge_install"]["protocol_version"] == protocol.PROTOCOL_VERSION


def _write_skill_tree(root, *, skill_md="---\nname: krita-relay\n---\n# skill\n"):
    root.mkdir(parents=True, exist_ok=True)
    for rel in installer.SKILL_FILES:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(skill_md if rel == "SKILL.md" else f"# {rel}\n")


def test_skill_install_project_global_and_dest_upgrade(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    home = tmp_path / "home"
    custom = tmp_path / "custom"
    project.mkdir()
    home.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    code, default_res = invoke(capsys, ["skill", "install"])
    assert code == 0 and default_res["ok"] is True
    default_dir = project / ".agents" / "skills" / "krita-relay"
    assert default_res["result"]["installed"] is True
    assert default_res["result"]["path"] == str(default_dir)
    assert (default_dir / "SKILL.md").is_file()
    assert default_res["result"]["files"] == sorted(installer.SKILL_FILES)
    code, reinstalled = invoke(capsys, ["skill", "install"])
    assert code == 0 and not reinstalled["result"].get("warnings")
    assert not list(default_dir.parent.glob(".skill-*.tar"))

    code, claude_res = invoke(capsys, ["skill", "install", "--target", "claude", "--scope", "global"])
    assert code == 0 and claude_res["ok"] is True
    claude_dir = home / ".claude" / "skills" / "krita-relay"
    assert claude_res["result"]["path"] == str(claude_dir)
    assert (claude_dir / "SKILL.md").is_file()

    # Clean managed install upgrades automatically without --force.
    managed_dir = custom / "krita-relay"
    _write_skill_tree(managed_dir, skill_md="---\nname: krita-relay\n---\nold\n")
    code, upgraded = invoke(capsys, ["skill", "install", "--dest", str(custom)])
    assert code == 0 and upgraded["ok"] is True
    assert (managed_dir / "SKILL.md").read_bytes() == (default_dir / "SKILL.md").read_bytes()

    # Customized install requires --force.
    (managed_dir / "notes.md").write_text("custom note")
    code, refused = invoke(capsys, ["skill", "install", "--dest", str(custom)])
    assert code == 1 and refused["error"]["code"] == "INVALID_PARAMS"
    assert (managed_dir / "notes.md").read_text() == "custom note"
    code, forced = invoke(capsys, ["skill", "install", "--dest", str(custom), "--force"])
    assert code == 0 and forced["ok"] is True
    assert not (managed_dir / "notes.md").exists()


@pytest.mark.parametrize("filename", installer.SKILL_FILES)
def test_skill_reinstall_keeps_local_edits_in_reported_archive(tmp_path, capsys, filename):
    argv = ["skill", "install", "--dest", str(tmp_path)]
    assert invoke(capsys, argv)[0] == 0
    path = tmp_path / installer.SKILL_NAME / filename
    original = path.read_bytes()
    customized = original + b"\nLocal workflow notes\n"
    path.write_bytes(customized)

    code, response = invoke(capsys, argv)
    assert code == 0 and path.read_bytes() == original
    archive, = tmp_path.glob(".skill-*.tar")
    assert str(archive) in response["result"]["warnings"][0]
    with tarfile.open(archive) as bundle:
        assert bundle.extractfile(f"{installer.SKILL_NAME}/{filename}").read() == customized


@pytest.mark.parametrize("args", [
    ["skill", "install", "--dest", "/tmp/skills", "--target", "claude"],
    ["skill", "install", "--dest", "/tmp/skills", "--scope", "global"],
    ["skill", "install", "--dest", "   "],
])
def test_skill_install_rejects_conflicting_or_empty_dest(args, capsys, monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("install_skill should not run on invalid arguments")

    monkeypatch.setattr(installer, "install_skill", unexpected)
    code, envelope = invoke(capsys, args)
    assert code == 1 and envelope["error"]["code"] == "INVALID_PARAMS"


def test_install_skill_missing_resources_and_rollback(tmp_path, monkeypatch):
    empty_pkg = tmp_path / "empty_pkg"
    empty_pkg.mkdir()
    monkeypatch.setattr(installer.resources, "files", lambda _: empty_pkg)
    with monkeypatch.context() as missing:
        fake_file = tmp_path / "nowhere" / "cli" / "src" / "krita_relay" / "installer.py"
        missing.setattr(installer, "__file__", str(fake_file))
        with pytest.raises(protocol.OpError) as err:
            installer.install_skill(dest=str(tmp_path / "out"))
        assert err.value.code == protocol.OPERATION_FAILED

    dest = tmp_path / "skills"
    existing = dest / "krita-relay"
    _write_skill_tree(existing, skill_md="---\nname: krita-relay\n---\nkeep me\n")
    real_replace = os.replace

    def fail_stage_replace(src, dst):
        if ".stage-" in Path(src).name:
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(installer.os, "replace", fail_stage_replace)
    with pytest.raises(protocol.OpError, match="disk full"):
        installer.install_skill(dest=str(dest))
    assert "keep me" in (existing / "SKILL.md").read_text()
    assert not list(dest.glob(".*.stage-*"))
    assert not list(dest.glob(".*.bak-*"))


def test_install_skill_refuses_unrelated_targets(tmp_path, monkeypatch):
    # Same-named unrelated project directory (refused even with --force).
    parent = tmp_path / "projects"
    unrelated = parent / "krita-relay"
    (unrelated / ".git").mkdir(parents=True)
    (unrelated / "README.md").write_text("important project")
    for force in (False, True):
        with pytest.raises(protocol.OpError) as err:
            installer.install_skill(dest=str(parent), force=force)
        assert err.value.code == protocol.INVALID_PARAMS
    assert (unrelated / "README.md").read_text() == "important project"

    # Same-named regular file (refused even with --force).
    file_parent = tmp_path / "files"
    file_parent.mkdir()
    same_file = file_parent / "krita-relay"
    same_file.write_text("keep file")
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(file_parent), force=True)
    assert err.value.code == protocol.INVALID_PARAMS
    assert same_file.read_text() == "keep file"


def test_install_skill_handles_symlinks(tmp_path, monkeypatch, make_symlink):
    parent = tmp_path / "projects"
    unrelated = parent / "krita-relay"
    (unrelated / ".git").mkdir(parents=True)
    (unrelated / "README.md").write_text("important project")
    # Symlinked parent pointing to another directory containing a same-named project.
    link_root = tmp_path / "proj"
    link_agents = link_root / ".agents"
    link_agents.mkdir(parents=True)
    make_symlink(link_agents / "skills", parent, target_is_directory=True)
    monkeypatch.chdir(link_root)
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(target="agents", scope="project", force=True)
    assert err.value.code == protocol.INVALID_PARAMS
    assert (unrelated / "README.md").read_text() == "important project"

    # Existing skill symlink requires --force and preserves symlink target.
    real_target = tmp_path / "real-skill"
    _write_skill_tree(real_target, skill_md="---\nname: krita-relay\n---\nlinked\n")
    sym_parent = tmp_path / "sym-skills"
    sym_parent.mkdir()
    sym_entry = sym_parent / "krita-relay"
    make_symlink(sym_entry, real_target, target_is_directory=True)
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(sym_parent), force=False)
    assert err.value.code == protocol.INVALID_PARAMS
    installer.install_skill(dest=str(sym_parent), force=True)
    assert not sym_entry.is_symlink()
    assert "linked" in (real_target / "SKILL.md").read_text()


def test_install_skill_refuses_source_overlap_and_case_aliases(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout" / "krita-relay"
    source = checkout / "skills" / "krita-relay"
    _write_skill_tree(source)
    (checkout / "README.md").write_text("# repo")
    monkeypatch.setattr(installer, "_skill_source", lambda: source)
    candidates = [source.parent, source, source / "references", checkout.parent]
    alias = source.with_name("KRITA-RELAY")
    if alias.exists() and os.path.samefile(alias, source):
        candidates.append(alias)
    case_parent = tmp_path / "checkout" / "skills_alias"
    case_parent.mkdir()
    alias_parent = source.parent
    if alias_parent.with_name("Skills").exists() and os.path.samefile(alias_parent.with_name("Skills"), alias_parent):
        candidates.append(alias_parent.with_name("Skills"))
    for dest in candidates:
        with pytest.raises(protocol.OpError) as err:
            installer.install_skill(dest=str(dest), force=True)
        assert err.value.code == protocol.INVALID_PARAMS
    assert (checkout / "README.md").read_text() == "# repo"
    assert (source / "SKILL.md").is_file()


def test_install_skill_manifest_ignores_extras(tmp_path, monkeypatch):
    source = tmp_path / "src-skill"
    _write_skill_tree(source)
    (source / ".DS_Store").write_bytes(b"junk")
    (source / "private-draft.md").write_text("do not copy")
    monkeypatch.setattr(installer, "_skill_source", lambda: source)
    dest = tmp_path / "dest"
    first = installer.install_skill(dest=str(dest))
    assert first["files"] == sorted(installer.SKILL_FILES)
    assert not (dest / "krita-relay" / ".DS_Store").exists()
    assert not (dest / "krita-relay" / "private-draft.md").exists()


def test_install_skill_manifest_rejects_symlinks(tmp_path, monkeypatch, make_symlink):
    source = tmp_path / "src-skill"
    _write_skill_tree(source)
    monkeypatch.setattr(installer, "_skill_source", lambda: source)
    outside = tmp_path / "outside.md"
    outside.write_text("secret")
    (source / "SKILL.md").unlink()
    make_symlink(source / "SKILL.md", outside)
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(tmp_path / "dest2"))
    assert err.value.code == protocol.OPERATION_FAILED


def test_install_skill_file_dest_backup_warning_and_bad_user_path(tmp_path, monkeypatch, capsys):
    code, bad_user = invoke(capsys, ["skill", "install", "--dest", "~nonexistent_krita-relay_user_xyz/skills"])
    assert code == 1 and bad_user["ok"] is False and bad_user["error"]["code"] == "INVALID_PARAMS"

    file_dest = tmp_path / "not-a-dir"
    file_dest.write_text("file")
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(file_dest))
    assert err.value.code == protocol.OPERATION_FAILED

    dest = tmp_path / "dest"
    installer.install_skill(dest=str(dest))
    unlink = os.unlink

    def fail_archive_cleanup(path, **kwargs):
        if Path(path).name.startswith(".skill-"):
            raise PermissionError("locked archive")
        unlink(path, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_archive_cleanup)
    second = installer.install_skill(dest=str(dest))
    warning, = second["warnings"]
    assert warning.startswith("Skill installed.")
    assert "Bridge installed." not in warning


def test_install_skill_short_file_path_and_backup_recovery_messages(tmp_path, monkeypatch):
    empty_pkg = tmp_path / "empty_pkg"
    empty_pkg.mkdir()
    monkeypatch.setattr(installer.resources, "files", lambda _: empty_pkg)
    monkeypatch.setattr(installer, "__file__", "/installer.py")
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(tmp_path / "out"))
    assert err.value.code == protocol.OPERATION_FAILED

    dest = tmp_path / "skills"
    existing = dest / "krita-relay"
    _write_skill_tree(existing, skill_md="---\nname: krita-relay\n---\nkeep\n")
    source = tmp_path / "src-skill"
    _write_skill_tree(source)
    monkeypatch.setattr(installer, "_skill_source", lambda: source)
    real_replace = os.replace

    def fail_stage_and_restore(src, dst):
        if ".stage-" in Path(src).name or ".bak-" in Path(src).name:
            raise OSError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(installer.os, "replace", fail_stage_and_restore)
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(dest))
    bak, = dest.glob(".*.bak-*")
    assert f"backup still at {bak}" in err.value.message

    monkeypatch.setattr(installer.os, "replace", real_replace)
    real_replace(bak, existing)
    real_open = installer.tarfile.open

    def fail_tar(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr(installer.tarfile, "open", fail_tar)
    result = installer.install_skill(dest=str(dest))
    monkeypatch.setattr(installer.tarfile, "open", real_open)
    assert any(".bak-" in w and "no space" in w for w in result["warnings"])


def test_install_respects_pre_swap_timeout(bridge_install, tmp_path):
    _, dest = bridge_install
    write_bridge(dest, OLD_BRIDGE_VERSION)
    old = bridge_contents(dest)
    with pytest.raises(protocol.OpError) as err:
        installer.install_bridge(deadline_mono=0.0)
    assert err.value.code == protocol.TIMEOUT
    assert bridge_contents(dest) == old
    assert not list(dest.glob(".*.stage-*"))

    skill_dest = tmp_path / "skills"
    _write_skill_tree(skill_dest / "krita-relay", skill_md="---\nname: krita-relay\n---\nkeep\n")
    with pytest.raises(protocol.OpError) as err:
        installer.install_skill(dest=str(skill_dest), deadline_mono=0.0)
    assert err.value.code == protocol.TIMEOUT
    assert "keep" in (skill_dest / "krita-relay" / "SKILL.md").read_text()
    assert not list(skill_dest.glob(".*.stage-*"))


def test_doctor_disconnected_partial(runtime_env, capsys):
    pykrita = installer.pykrita_dir()
    pykrita.mkdir(parents=True, exist_ok=True)
    # Empty package directory + empty .desktop is incomplete, not installed.
    (pykrita / installer.NAMES[0]).mkdir()
    (pykrita / installer.NAMES[1]).write_text("")
    code, empty_partial = invoke(capsys, ["doctor"])
    assert code != 0
    assert empty_partial["error"]["details"]["bridge_install"]["installed"] is False
    assert empty_partial["error"]["details"]["bridge_install"]["partial"] is True
    assert "incomplete" in empty_partial["error"]["message"]


def test_doctor_disconnected_symlink(runtime_env, capsys, make_symlink):
    pykrita = installer.pykrita_dir()
    pykrita.mkdir(parents=True)
    # Valid package symlink without .desktop is partial, not broken symlink.
    real_pkg = pykrita.parent / "real_pkg"
    real_pkg.mkdir()
    make_symlink(pykrita / installer.NAMES[0], real_pkg, target_is_directory=True)
    code, partial_link = invoke(capsys, ["doctor"])
    assert code != 0
    assert partial_link["error"]["details"]["bridge_install"]["broken_symlink"] is False
    assert partial_link["error"]["details"]["bridge_install"]["partial"] is True
    assert "incomplete" in partial_link["error"]["message"]

    # Regular file at plugin directory path reports invalid_type.
    (pykrita / installer.NAMES[0]).unlink()
    (pykrita / installer.NAMES[0]).write_text("not a dir")
    code, invalid = invoke(capsys, ["doctor"])
    assert code != 0 and invalid["error"]["details"]["bridge_install"]["invalid_type"] is True

    # Broken symlink reports broken_symlink.
    (pykrita / installer.NAMES[0]).unlink()
    make_symlink(pykrita / installer.NAMES[0], pykrita / "missing-target")
    code, broken = invoke(capsys, ["doctor"])
    assert code != 0
    assert broken["error"]["details"]["bridge_install"]["broken_symlink"] is True
    assert "broken" in broken["error"]["message"]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="requires POSIX mode checks as a non-root user")
@pytest.mark.parametrize("subdir", [".", installer.NAMES[0]])
def test_doctor_unreadable_bridge_directory_reports_unknown_installation(runtime_env, capsys, subdir):
    pykrita = installer.pykrita_dir()
    write_bridge(pykrita, __version__)
    directory = pykrita / subdir
    directory.chmod(0o000)
    try:
        code, unreadable = invoke(capsys, ["doctor"])
    finally:
        directory.chmod(0o700)
    assert code != 0 and unreadable["error"]["code"] == "KRITA_NOT_CONNECTED"
    assert unreadable["error"]["details"]["bridge_install"]["installed"] is None
    assert unreadable["error"]["details"]["bridge_install"]["error"]


@pytest.mark.parametrize("disk_version,proto", [(None, None), (OLD_BRIDGE_VERSION, 4), (__version__, 4)])
def test_doctor_protocol_mismatch_without_matching_bridge_suggests_install(runtime_env, capsys, disk_version, proto):
    if disk_version is not None:
        write_bridge(installer.pykrita_dir(), disk_version, protocol_version=proto)
    with doctor_peer(runtime_env, protocol_version=999) as (discovery, _):
        code, envelope = invoke(capsys, ["doctor"])
    assert code != 0 and envelope["error"]["code"] == "PROTOCOL_MISMATCH"
    assert "krita-relay bridge install" in envelope["error"]["message"]
    assert "bridge_error" in envelope["error"]["details"]


def test_dev_install_bridge_refuses_self_source_and_is_idempotent(tmp_path, monkeypatch, capsys):
    from scripts import dev_install_bridge

    fake_root = tmp_path / "repo"
    bridge_dir = fake_root / "bridge"
    write_bridge(bridge_dir, __version__)
    monkeypatch.setattr(dev_install_bridge, "ROOT", fake_root)

    # Pointing destination at bridge/ itself must fail without deleting source.
    monkeypatch.setenv("KRITA_RELAY_PYKRITA_DIR", str(bridge_dir))
    assert dev_install_bridge.main([]) == 1
    assert (bridge_dir / "krita_relay_bridge" / "plugin.py").is_file()
    assert (bridge_dir / "krita_relay_bridge.desktop").is_file()
    assert not (bridge_dir / "krita_relay_bridge").is_symlink()

    # Windows copies both resources without requiring symlink privileges.
    dest = tmp_path / "pykrita"
    monkeypatch.setenv("KRITA_RELAY_PYKRITA_DIR", str(dest))
    for _ in range(2):
        assert dev_install_bridge.main([]) == 0
        for name in installer.NAMES:
            assert (dest / name).is_symlink() == (os.name != "nt")
            assert os.path.samefile(dest / name, bridge_dir / name) == (os.name != "nt")
        assert bridge_contents(dest) == bridge_contents(bridge_dir)
    capsys.readouterr()


def test_skill_install_help_omits_default_none(capsys):
    assert main(["skill", "install", "--help"]) == 0
    help_text = capsys.readouterr().out
    assert "(default: None)" not in help_text


def test_doctor_surfaces_modal_open_and_host_capabilities(runtime_env, capsys):
    caps = {
        "available": ["undo_actions", "document_export"],
        "missing": ["mirror_actions"],
        "unchecked": [{"name": "history_dock", "reason": "no_open_document"}],
        "note": "Method presence does not guarantee every runtime overload works.",
    }
    status_calls = []

    def handler(request, _):
        if request["op"] == "hello":
            return {"protocol_version": 1, "plugin_version": __version__}
        status_calls.append(request["params"])
        return {"protocol_version": 1, "plugin_version": __version__, "modal_open": True, "host_capabilities": caps}

    with socket_bridge(protocol.config_dir(), handler):
        code, envelope = invoke(capsys, ["doctor"])
    assert status_calls == [{"include_capabilities": True}]
    assert code == 0 and envelope["ok"] is True
    res = envelope["result"]
    assert res["modal_open"] is True
    assert res["host_capabilities"] == caps
    assert any("modal dialog" in w.lower() for w in res["warnings"])
    assert any("mirror_actions" in w for w in res["warnings"])


def test_doctor_reports_busy_modal_without_misclassifying_as_disconnected(runtime_env, capsys):
    def handler(request, conn):
        if request["op"] == "hello":
            return {"protocol_version": 1, "plugin_version": __version__}
        conn.sendall(protocol.encode(protocol.failure(
            request["id"], protocol.BUSY, "modal open",
            details={"outcome": "not_applied", "phase": "modal_guard", "reason": "modal_open"},
        )))
        return None

    with socket_bridge(protocol.config_dir(), handler):
        code, envelope = invoke(capsys, ["doctor"])
    assert code == 1 and envelope["ok"] is False
    error = envelope["error"]
    assert error["code"] == protocol.BUSY
    assert error["details"]["bridge_connected"] is True
    assert error["details"]["modal_open"] is True
    assert error["details"]["reason"] == "modal_open"
    assert "modal dialog" in error["message"].lower()


def test_doctor_handles_malformed_missing_capabilities_and_cli_preserves_busy_reason(runtime_env, capsys):
    from krita_relay import kernel, ops_client

    def bad_caps_handler(request, _):
        if request["op"] == "hello":
            return {"protocol_version": 1, "plugin_version": __version__}
        return {"protocol_version": 1, "plugin_version": __version__,
                "host_capabilities": {"available": [], "missing": [123], "unchecked": []}}

    with socket_bridge(protocol.config_dir(), bad_caps_handler):
        code, envelope = invoke(capsys, ["doctor"])
    assert code == 0 and envelope["ok"] is True

    # OpsClient.call preserves reason="queue_full" when hello fails before business send.
    class _FakeConnectClient(ops_client.OpsClient):
        def _connect(self):
            raise protocol.OpError(
                protocol.BUSY, "queue_full",
                details=protocol.write_details({"outcome": "not_applied", "phase": "queue", "reason": "queue_full"}),
            )

    with pytest.raises(protocol.OpError) as err:
        _FakeConnectClient("req", protocol.monotonic() + 5).call("doc.crop", {"document_id": None})
    assert err.value.details["outcome"] == "not_applied"
    assert err.value.details["reason"] == "queue_full"

    # kernel._batch preserves reason="modal_open" when step-1 doc.info fails.
    class _ModalBridge:
        last_write = None

        def handshake(self):
            return {"features": ["source_guard_v1", "local_recolor_v2", "recolor_export_v1"]}

        def call(self, op, params=None):
            raise protocol.OpError(
                protocol.BUSY, "modal open",
                details=protocol.write_details({"outcome": "not_applied", "phase": "modal_guard", "reason": "modal_open"}),
            )

    steps = [{"domain": "file", "command": "+export", "layer": None, "params": {"path": "/abs/out.png"}}]
    with pytest.raises(protocol.OpError) as batch_err:
        kernel.execute("cli", "batch", {"steps": steps}, request_id="r", deadline_mono=protocol.monotonic() + 5,
                       config=runtime_env, options={}, client=_ModalBridge())
    assert batch_err.value.details["failed_effect"]["outcome"] == "not_applied"
    assert batch_err.value.details["failed_effect"]["reason"] == "modal_open"
