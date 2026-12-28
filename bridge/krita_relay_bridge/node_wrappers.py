"""Ownership for temporary wrappers returned by specific libkis factories."""
import sys

from PyQt5 import sip

from .qt_compat import QObject


def _own_wrapper(obj):
    # Some Krita 5 SIP bindings leave the freshly allocated wrapper unowned.
    # Only these known factories are safe. Borrowed UI objects must stay with Qt.
    if isinstance(obj, QObject) and obj.parent() is None and not sip.ispyowned(obj):
        sip.transferback(obj)


def _own_nodes(nodes):
    # Claim the entire list even if the caller stops after the first match.
    for node in nodes:
        _own_wrapper(node)
    return nodes


def child_nodes(parent):
    return _own_nodes(parent.childNodes())


def view_nodes(view):
    return _own_nodes(view.selectedNodes())


def mask_selection(mask):
    selection = mask.selection()
    _own_wrapper(selection)
    return selection


def _session_list(owner, owner_type, items, item_type):
    # Krita::documents returns new Document(doc, false). The Window and
    # View wrappers connect signals to existing UI objects. All three
    # factories allocate temporary wrappers for the caller, unlike dockers().
    krita = sys.modules.get("krita")
    if type(owner) is getattr(krita, owner_type, None):
        wrapper = getattr(krita, item_type, None)
        for item in items:
            if type(item) is wrapper:
                _own_wrapper(item)
    return items


def app_documents(app):
    return _session_list(app, "Krita", app.documents(), "Document")


def app_windows(app):
    return _session_list(app, "Krita", app.windows(), "Window")


def window_views(window):
    return _session_list(window, "Window", window.views(), "View")
