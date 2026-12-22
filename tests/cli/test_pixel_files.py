import os
import stat
import time

import pytest

from krita_relay.paths import gc_pixels,pixel_exchange
from krita_relay.contract.wire.protocol import cache_dir


def test_private_creation_cleanup_and_current_paths_excluded(tmp_path,monkeypatch):
    monkeypatch.setenv('KRITA_RELAY_CONFIG_DIR',str(tmp_path/'config'))
    monkeypatch.setenv('KRITA_RELAY_CACHE_DIR',str(tmp_path/'cache'))
    with pytest.raises(RuntimeError):
        with pixel_exchange() as paths:
            assert len(set(paths))==2
            for path in paths:
                assert path.is_file() and stat.S_IMODE(path.stat().st_mode)==0o600
                os.utime(path,(0,0))
            req_dir = paths[0].parent
            assert req_dir == paths[1].parent and req_dir.name.startswith("req-")
            assert stat.S_IMODE(req_dir.stat().st_mode) == 0o700
            os.utime(req_dir, (0, 0))
            gc_pixels(exclude=(req_dir,))
            assert all(path.is_file() for path in paths)
            os.utime(req_dir)
            with pixel_exchange() as parallel:
                assert parallel[0].parent != req_dir
                assert all(path.is_file() for path in paths)
            raise RuntimeError('cleanup')
    assert not req_dir.exists()
    assert not list((cache_dir() / "pixels").iterdir())


def test_late_output_cannot_recreate_exchange_and_gc_reclaims_stale_entries(tmp_path,monkeypatch):
    monkeypatch.setenv('KRITA_RELAY_CONFIG_DIR',str(tmp_path/'config'))
    monkeypatch.setenv('KRITA_RELAY_CACHE_DIR',str(tmp_path/'cache'))
    with pixel_exchange() as paths:
        late=paths[0]
    assert not late.parent.exists()
    with pytest.raises(FileNotFoundError):
        late.write_bytes(b'late bridge output')
    directory = cache_dir() / "pixels"
    abandoned = directory / "req-abandoned"
    abandoned.mkdir()
    (abandoned / "output.bin").write_bytes(b"orphan")
    legacy = directory / "px-legacy.bin"
    legacy.write_bytes(b"legacy")
    for path in (abandoned, legacy):
        os.utime(path, (time.time() - 86401,) * 2)
    view=cache_dir()/'views'/'view-public.png'
    view.write_bytes(b'public')
    with pixel_exchange() as fresh:
        assert not abandoned.exists() and not legacy.exists()
        assert all(path.exists() for path in fresh)
    assert not list(directory.iterdir())
    assert view.read_bytes()==b'public'
