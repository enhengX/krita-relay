import os
from krita_relay import paths
from krita_relay.config import load_config
from krita_relay.imaging.coords import document_point


def test_document_coordinates_use_independent_axes():
    region={'x':17,'y':23,'width':1031,'height':577}
    assert document_point(299,167,region,299,167)==(1048,600)
    x,y=document_point(149.5,83.5,region,299,167)
    assert (x,y)==(532.5,311.5)
    assert 167/(299/1031)!=577


def test_paths_are_private_and_env_respected(tmp_path, monkeypatch, assert_private):
    monkeypatch.setenv('KRITA_RELAY_CONFIG_DIR',str(tmp_path/'config'))
    monkeypatch.setenv('KRITA_RELAY_CACHE_DIR',str(tmp_path/'cache'))
    paths.prepare_paths()
    for directory in [paths.config_dir(),paths.cache_dir(),*(paths.cache_dir()/n for n in ['views','pixels','run','snapshots'])]:
        assert_private(directory, 0o700)
    output=paths.cache_dir()/'views'/'one.png'
    output.write_bytes(b'png')
    paths.private_file(output)
    assert_private(output, 0o600)


def test_gc_expires_old_and_over_limit_but_preserves_pending(tmp_path,monkeypatch):
    monkeypatch.setenv('KRITA_RELAY_CONFIG_DIR',str(tmp_path/'config'))
    monkeypatch.setenv('KRITA_RELAY_CACHE_DIR',str(tmp_path/'cache'))
    paths.prepare_paths()
    config=load_config()
    config['canvas'].update(view_ttl_seconds=10,view_max_files=2)
    directory=paths.cache_dir()/'views'
    now = 100000
    for name, age in [('a.png', 1), ('b.png', 2), ('c.png', 3), ('old.png', 99),
                      ('.pending-x.png', 99), ('.pending-stale.png', 86401)]:
        path=directory/name
        path.write_bytes(b'png')
        os.utime(path,(now - age, now - age))
    paths.gc_views(config,now=now)
    assert {p.name for p in directory.iterdir()}=={'a.png','b.png','.pending-x.png'}


def test_gc_reserves_capacity_for_next_view(tmp_path,monkeypatch):
    monkeypatch.setenv('KRITA_RELAY_CONFIG_DIR',str(tmp_path/'config'))
    monkeypatch.setenv('KRITA_RELAY_CACHE_DIR',str(tmp_path/'cache'))
    paths.prepare_paths()
    config=load_config()
    config['canvas']['view_max_files']=1
    old=paths.cache_dir()/'views'/'old.png'
    old.write_bytes(b'png')
    paths.gc_views(config,reserve=1)
    assert not old.exists()


def test_gc_snapshots_enforces_ttl_count_bytes_and_cleans_orphans(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    paths.prepare_paths()
    snap_dir = paths.cache_dir() / "snapshots"
    now = 100_000.0

    def add(sid, *, age=0, size=16):
        (snap_dir / f"snap-{sid}.bin").write_bytes(b"x" * size)
        meta = {
            "snapshot_id": sid,
            "created_at": now - age,
            "expires_at": now - age + paths.SNAPSHOT_TTL_SECONDS,
            "byte_size": size,
        }
        (snap_dir / f"snap-{sid}.json").write_text(json.dumps(meta), encoding="utf-8")

    s_old = "a" * 32
    s_new = [f"{i:032x}" for i in range(1, 6)]
    add(s_old, age=paths.SNAPSHOT_TTL_SECONDS + 5)
    for i, sid in enumerate(s_new):
        add(sid, age=10 - i)
    (snap_dir / f"snap-{'b' * 32}.bin").write_bytes(b"orphan")
    (snap_dir / f"snap-{'c' * 32}.json").write_text("{}", encoding="utf-8")
    pending = snap_dir / ".pending-snap-stale.json"
    pending.write_text("{}", encoding="utf-8")
    os.utime(pending, (now - paths.PENDING_SNAPSHOT_TTL_SECONDS - 10, now - paths.PENDING_SNAPSHOT_TTL_SECONDS - 10))

    paths.gc_snapshots(now=now)
    remaining = {p.name for p in snap_dir.iterdir()}
    expected_ids = s_new[1:]  # oldest valid (s_new[0]) evicted by max count 4
    assert remaining == {f"snap-{sid}.{ext}" for sid in expected_ids for ext in ("json", "bin")}

    # Reserve bytes forces eviction of older valid entries.
    monkeypatch.setattr(paths, "SNAPSHOT_MAX_BYTES", 40)
    paths.gc_snapshots(now=now, reserve_count=0, reserve_bytes=0)
    assert {p.name for p in snap_dir.iterdir()} == {
        f"snap-{sid}.{ext}" for sid in s_new[-2:] for ext in ("json", "bin")
    }
