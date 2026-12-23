import os
import stat

import pytest


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from krita_relay_bridge.qt_compat import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def assert_private():
    def check(path, mode):
        if os.name == "nt":
            from krita_relay.windows import check_private_path
            check_private_path(path)
        else:
            assert stat.S_IMODE(path.stat().st_mode) == mode
    return check


@pytest.fixture
def make_symlink():
    def link(path, target, **kwargs):
        try:
            path.symlink_to(target, **kwargs)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows requires Developer Mode or symlink privileges")
            raise
    return link
