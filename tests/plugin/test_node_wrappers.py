"""Repeated layer traversal must not keep retired Krita paint devices alive."""
import ast
from pathlib import Path
import sys
from types import SimpleNamespace

from PyQt5 import sip
from PyQt5.QtCore import QObject
import pytest

from krita_relay_bridge import node_wrappers as wrappers


NODE_LISTS = [(wrappers.child_nodes, "childNodes"), (wrappers.view_nodes, "selectedNodes")]
FACTORIES = [*NODE_LISTS, (wrappers.mask_selection, "selection")]


def unowned_wrapper():
    # Model a fresh libkis wrapper returned without SIP transferring ownership.
    obj = QObject()
    sip.transferto(obj, None)
    assert obj.parent() is None and not sip.ispyowned(obj)
    return obj


@pytest.mark.parametrize("read,method", NODE_LISTS)
def test_even_unvisited_siblings_are_owned_before_a_caller_can_stop(read, method):
    first, last = unowned_wrapper(), unowned_wrapper()
    owner = SimpleNamespace(**{method: lambda: [first, None, last]})
    assert next(iter(read(owner))) is first
    assert sip.ispyowned(first) and sip.ispyowned(last)


@pytest.mark.parametrize("read,method", FACTORIES)
def test_fresh_wrapper_is_released_only_after_its_last_reference(read, method):
    destroyed = []

    def create():
        obj = unowned_wrapper()
        obj.destroyed.connect(lambda: destroyed.append(True))
        return obj if method == "selection" else [obj]

    result = read(SimpleNamespace(**{method: create}))
    retained = result if method == "selection" else result[0]
    del result
    assert sip.ispyowned(retained) and not destroyed
    del retained
    assert destroyed == [True]


@pytest.mark.parametrize("read,method", FACTORIES)
def test_preserves_existing_ownership_and_fake_objects(read, method, monkeypatch):
    parent = QObject()
    child = QObject(parent)
    owned = QObject()
    assert not sip.ispyowned(child) and sip.ispyowned(owned)
    monkeypatch.setattr(sip, "transferback", lambda obj: pytest.fail("Unexpected ownership transfer"))
    values = [owned, child, None, object()]
    if method == "selection":
        for obj in values:
            assert read(SimpleNamespace(selection=lambda: obj)) is obj
    else:
        assert read(SimpleNamespace(**{method: lambda: values})) == values
    assert child.parent() is parent and not sip.ispyowned(child)
    assert sip.ispyowned(owned)


SESSION_LISTS = [
    (wrappers.app_documents, "documents", "Krita", "Document"),
    (wrappers.app_windows, "windows", "Krita", "Window"),
    (wrappers.window_views, "views", "Window", "View"),
]


@pytest.fixture
def bindings(monkeypatch):
    classes = {name: type(name, (QObject,), {}) for name in ("Document", "Window", "View", "Krita")}
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(**classes))
    return classes


@pytest.mark.parametrize("read,method,owner_kind,item_kind", SESSION_LISTS)
def test_temporary_session_wrappers_are_released_after_last_use(bindings, read, method, owner_kind, item_kind):
    owner = bindings[owner_kind]()
    destroyed = []

    def create():
        items = [bindings[item_kind](), bindings[item_kind]()]
        for item in items:
            sip.transferto(item, None)
            item.destroyed.connect(lambda: destroyed.append(True))
        return items

    setattr(owner, method, create)
    retained = next(iter(read(owner)))
    assert sip.ispyowned(retained) and len(destroyed) == 1
    del retained
    assert len(destroyed) == 2


@pytest.mark.parametrize("read,method,owner_kind,item_kind", SESSION_LISTS)
def test_session_lists_do_not_claim_unknown_or_borrowed_objects(bindings, read, method, owner_kind, item_kind):
    owner_type, item_type = bindings[owner_kind], bindings[item_kind]
    owner = owner_type()
    proxy = type("Proxy", (owner_type,), {})()
    child, owned = item_type(owner), item_type()
    unknown = [QObject(), type("Other", (item_type,), {})()]
    borrowed = item_type()
    for obj in [*unknown, borrowed]:
        sip.transferto(obj, None)
    try:
        items = [child, owned, *unknown, None, object()]
        setattr(owner, method, lambda: items)
        setattr(proxy, method, lambda: [borrowed])
        assert read(owner) is items
        assert read(proxy) == [borrowed]
        assert sip.ispyowned(owned) and child.parent() == owner
        assert not any(sip.ispyowned(obj) for obj in [child, *unknown, borrowed])
    finally:
        for obj in [*unknown, borrowed]:
            sip.transferback(obj)


def test_bridge_node_lists_always_pass_through_ownership_helpers():
    bridge = Path(__file__).resolve().parents[2] / "bridge"
    bypasses = []
    probe = bridge.parent / "scripts/krita_live/probe.py"
    for path in [*bridge.rglob("*.py"), probe]:
        if path == Path(wrappers.__file__).resolve():
            continue
        tree = ast.parse(path.read_text(encoding="utf8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"childNodes", "selectedNodes", "documents", "windows", "views"}:
                    bypasses.append(f"{path.relative_to(bridge.parent)}:{node.lineno} {node.func.attr}")
    assert not bypasses
