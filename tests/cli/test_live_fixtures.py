"""Fixture staging tests never access the network or require the original images."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from urllib.request import Request

import pytest

from scripts.krita_live import fixtures


@pytest.fixture
def setup(tmp_path, monkeypatch):
    directory, run = tmp_path / "fixtures", tmp_path / "run"
    directory.mkdir()
    data = b"tiny re-usable test fixture"
    image = replace(fixtures.FIXTURES["anime"], digest=sha256(data).hexdigest())
    monkeypatch.setitem(fixtures.FIXTURES, "anime", image)
    calls = []

    def open_response(request, timeout):
        calls.append(request.full_url)
        assert request.full_url == image.url and request.type == "https"
        assert 0 < timeout <= 60
        return BytesIO(setup_data.content)

    def fake_opener(handler):
        assert isinstance(handler, fixtures._HttpsRedirect)
        return SimpleNamespace(open=open_response)

    monkeypatch.setattr(fixtures, "build_opener", fake_opener)
    setup_data = SimpleNamespace(directory=directory, run=run, image=image, content=data, calls=calls)
    return setup_data


def test_offline_selection_is_exact_and_digest_pinned(setup):
    (setup.directory / "unrelated.txt").write_text("unselected")
    (setup.directory / setup.image.filename).write_bytes(setup.content)
    result = fixtures.stage_fixtures(setup.directory, setup.run, {"anime"})
    assert result == {"anime": setup.image.digest} and not setup.calls
    assert [path.name for path in setup.run.iterdir()] == [setup.image.filename]
    assert (setup.run / setup.image.filename).read_bytes() == setup.content


def test_local_checks_reject_unknown_or_missing_without_downloading(setup):
    assert fixtures.stage_fixtures(setup.directory, setup.run, set()) == {}
    with pytest.raises(ValueError, match="Unknown"):
        fixtures.stage_fixtures(setup.directory, setup.run, {"../private"}, download=True)
    (setup.directory / setup.image.filename).write_bytes(setup.content)
    with pytest.raises(FileNotFoundError, match="photo.jpg"):
        fixtures.stage_fixtures(setup.directory, setup.run, {"anime", "photo"})
    assert not setup.calls and not setup.run.exists()


def test_existing_corrupt_input_is_never_refetched_or_replaced(setup):
    local = setup.directory / setup.image.filename
    local.write_bytes(b"original")
    with pytest.raises(ValueError, match="SHA-256"):
        fixtures.stage_fixtures(setup.directory, setup.run, {"anime"}, download=True)
    assert not setup.calls and local.read_bytes() == b"original" and not setup.run.exists()


def test_staging_refuses_existing_run_file_before_fetch(setup):
    setup.run.mkdir()
    local = setup.run / setup.image.filename
    local.write_bytes(b"unchanged")
    with pytest.raises(FileExistsError):
        fixtures.stage_fixtures(setup.directory, setup.run, {"anime"}, download=True)
    assert local.read_bytes() == b"unchanged" and not setup.calls


def test_verified_download_is_cached_for_offline_reuse(setup):
    directory = setup.directory / "nested"
    fixtures.stage_fixtures(directory, setup.run, {"anime"}, download=True)
    assert (directory / setup.image.filename).read_bytes() == setup.content
    again = setup.run / "another"
    fixtures.stage_fixtures(directory, again, {"anime"})
    assert (again / setup.image.filename).read_bytes() == setup.content
    assert setup.calls == [setup.image.url]


@pytest.mark.parametrize("fault", ["oversize", "digest"])
def test_invalid_download_leaves_no_file(setup, monkeypatch, fault):
    if fault == "oversize":
        assert fixtures._MAX_BYTES == 25 * 1024 * 1024
        monkeypatch.setattr(fixtures, "_MAX_BYTES", len(setup.content) - 1)
    else:
        setup.content = b"invalid"
    with pytest.raises(ValueError, match="25 MiB" if fault == "oversize" else "SHA-256"):
        fixtures.stage_fixtures(setup.directory, setup.run, {"anime"}, download=True)
    assert setup.calls == [setup.image.url]
    assert not list(setup.directory.iterdir()) and not setup.run.exists()


@pytest.mark.parametrize("url", ["http://example.org/a", "ftp://example.org/a", "file:///local"])
def test_redirects_must_stay_https(url):
    request = Request(fixtures.FIXTURES["anime"].url)
    with pytest.raises(ValueError, match="non-HTTPS"):
        fixtures._HttpsRedirect().redirect_request(request, None, 302, "Found", {}, url)
