import os

import pytest


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from krita_relay_bridge.qt_compat import QApplication

    return QApplication.instance() or QApplication([])
