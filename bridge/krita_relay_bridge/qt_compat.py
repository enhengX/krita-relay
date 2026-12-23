"""PyQt5 imports and constant aliases for Krita 5."""
from __future__ import annotations

from PyQt5.QtCore import QAbstractItemModel, QByteArray, QCoreApplication, QModelIndex, QObject, QSize, QTimer, Qt, pyqtSlot
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import QApplication

QT_API = "PyQt5"

USER_ACCESS_OPTION = QLocalServer.UserAccessOption
CONNECTED_STATE = QLocalSocket.ConnectedState
KEEP_ASPECT_RATIO = Qt.KeepAspectRatio
SMOOTH_TRANSFORMATION = Qt.SmoothTransformation

__all__ = [
    "CONNECTED_STATE",
    "KEEP_ASPECT_RATIO",
    "QAbstractItemModel",
    "QApplication",
    "QByteArray",
    "QColor",
    "QCoreApplication",
    "QImage",
    "QLocalServer",
    "QLocalSocket",
    "QModelIndex",
    "QObject",
    "QSize",
    "QT_API",
    "QTimer",
    "Qt",
    "SMOOTH_TRANSFORMATION",
    "USER_ACCESS_OPTION",
    "pyqtSlot",
]
