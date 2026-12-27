import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.documents import DocumentRegistry

from .fakes import FakeApp, FakeDocument, FakeView, FakeWindow


def test_previous_bridge_document_id_cannot_resolve_to_a_new_document():
    old_doc = FakeDocument("old.png")
    old_registry = DocumentRegistry(lambda: FakeApp([old_doc], active=old_doc))
    old_id, _ = old_registry.resolve(None)
    new_doc = FakeDocument("new.png")
    new_registry = DocumentRegistry(lambda: FakeApp([new_doc], active=new_doc))
    new_registry.resolve(None)
    with pytest.raises(OpError) as error:
        new_registry.resolve(old_id)
    assert error.value.code == protocol.DOCUMENT_CLOSED


def test_view_only_clone_stays_resolvable_until_its_last_view_closes():
    clone = FakeDocument("document.kra")
    window = FakeWindow([FakeView(clone), FakeView(clone)])
    app = FakeApp([], windows=[window])  # libkis clone + addView omits documents()
    registry = DocumentRegistry(lambda: app)
    clone_id, _ = registry.resolve(None)
    assert registry.open_documents() == [(clone_id, clone)]
    assert registry.resolve(clone_id) == (clone_id, clone)
    window._views.clear()
    window._active = None
    with pytest.raises(OpError) as error:
        registry.resolve(clone_id)
    assert error.value.code == protocol.DOCUMENT_CLOSED


def test_document_name_resolves_and_duplicate_names_require_id():
    first, second = FakeDocument("same.png"), FakeDocument("same.png")
    app = FakeApp([first], active=first)
    registry = DocumentRegistry(lambda: app)
    first_id, _ = registry.resolve("same.png")
    app.docs.append(second)
    assert registry.resolve(first_id) == (first_id, first)
    with pytest.raises(OpError) as error:
        registry.resolve("same.png")
    assert error.value.code == protocol.INVALID_PARAMS


def test_document_id_takes_precedence_over_another_documents_name():
    first = FakeDocument("original.png")
    app = FakeApp([first], active=first)
    registry = DocumentRegistry(lambda: app)
    first_id, _ = registry.resolve(None)
    app.docs.append(FakeDocument(first_id))
    assert registry.resolve(first_id) == (first_id, first)
    app.docs.remove(first)
    with pytest.raises(OpError) as error:
        registry.resolve(first_id)
    assert error.value.code == protocol.DOCUMENT_CLOSED


def test_closed_document_releases_history():
    original = FakeDocument()
    app = FakeApp([original], active=original)
    registry = DocumentRegistry(lambda: app)
    doc_id, _ = registry.resolve(None)
    registry.history.record_write(doc_id, "Crop", (10, 20))
    assert registry.history.for_document(doc_id).undo
    app.docs.clear()
    registry.open_documents()
    assert not registry.history._documents


@pytest.mark.parametrize("bad_id", ["", 123])
def test_empty_or_nonstring_document_id_is_rejected(bad_id):
    doc = FakeDocument("unsaved.png")
    doc.fileName = lambda: ""
    registry = DocumentRegistry(lambda: FakeApp([doc], active=doc))
    with pytest.raises(OpError) as error:
        registry.resolve(bad_id)
    assert error.value.code == protocol.INVALID_PARAMS
