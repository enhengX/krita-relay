"""Stage only the selected reference images. Network access is opt-in."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import stat
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


@dataclass(frozen=True)
class Fixture:
    filename: str
    url: str
    digest: str


_MAX_BYTES = 25 * 1024 * 1024
_TIMEOUT = 30
_AGENT = "KritaRelay live checks (https://github.com/enhengX/krita-relay)"

FIXTURES = {
    # Tyson Tan, Electric Hearts.
    "anime": Fixture(
        "anime.png",
        "https://tysontan.com/wp-content/uploads/electrichearts_20250824A_kiki_full.png",
        "d887a4104d9fa4b233132205488c2d48990a4543212d4ac6ab74f2d1ededf6b9",
    ),
    # Vincent van Gogh, The Starry Night.
    "impasto": Fixture(
        "impasto.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/0/01/Vincent_van_Gogh_-_Starry_Night_-_Google_Art_Project.jpg",
        "64d0573d7c72bef00a7a1380e3e3873825c69acb897ab664e2b81a90072aba97",
    ),
    # Raita Futo, Autumn colored Japanese Alps (CC BY 2.0).
    "photo": Fixture(
        "photo.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/4/43/Autumn_colored_Japanese_Alps_%2851830705742%29.jpg",
        "5bf8754967d0e7a8a29d50757e1670c3114a6e26d5bb6c59d0e40235ff59924e",
    ),
    # Kasuga, Adult Wikipe-tan (CC BY-SA 3.0).
    "portrait": Fixture(
        "portrait.png",
        "https://upload.wikimedia.org/wikipedia/commons/6/64/Adult_Wikipe-tan.png",
        "4f8299823d31e9bd297dda6c285b1f9dec48122dee9c9c3c117ababb71d2b3e2",
    ),
}


class _HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Refusing a non-HTTPS fixture redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _verified(stream, fixture):
    data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError(f"{fixture.filename} exceeds the 25 MiB limit")
    if sha256(data).hexdigest() != fixture.digest:
        raise ValueError(f"SHA-256 mismatch for {fixture.filename}")
    return data


def _load(directory, fixture, download):
    path = directory / fixture.filename
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not download:
            raise FileNotFoundError(f"Missing fixture {path}. Supply the image or enable downloads.") from None
    else:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular file for {fixture.filename}")
        with path.open("rb") as stream:
            return _verified(stream, fixture)

    request = Request(fixture.url, headers={"User-Agent": _AGENT})
    with build_opener(_HttpsRedirect()).open(request, timeout=_TIMEOUT) as response:
        data = _verified(response, fixture)
    directory.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as cache:
        cache.write(data)
    return data


def cache_fixtures(directory: Path, names: set[str]) -> None:
    for name in sorted(names):
        _load(directory, FIXTURES[name], download=True)


def stage_fixtures(directory: Path, run: Path, names: set[str], *, download: bool = False) -> dict[str, str]:
    """Copy verified bytes to a fresh run, returning the digest of each named input."""
    unknown = names.difference(FIXTURES)
    if unknown:
        raise ValueError(f"Unknown fixture names: {sorted(unknown)}")
    if not names:
        return {}
    if directory.resolve() == run.resolve():
        raise ValueError("Choose a run directory separate from the fixture cache")
    selected = {name: FIXTURES[name] for name in sorted(names)}
    for item in selected.values():
        destination = run / item.filename
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
    # Verify the full set before creating a partial run or opening an existing file for writing.
    inputs = {name: _load(directory, item, download) for name, item in selected.items()}
    run.mkdir(parents=True, exist_ok=True)
    for name, item in selected.items():
        with (run / item.filename).open("xb") as target:
            target.write(inputs[name])
    return {name: item.digest for name, item in selected.items()}
