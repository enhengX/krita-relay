"""document_id <-> libkis Document mapping and liveness checks.

libkis returns a new Document wrapper on every call; compare with == (underlying KisDocument)
to identify the same document. Closed documents silently no-op on libkis calls, so every op
must pass through resolve() to verify liveness first.
"""
from __future__ import annotations

import uuid
from typing import Callable

from . import protocol
from .dispatch import OpError
from .node_wrappers import app_documents, app_windows, window_views
from .ops.unnamed import HistoryLedger


class DocumentRegistry:
    def __init__(self, app: Callable[[], object]):
        self._app = app
        self._entries: list[tuple[str, object]] = []
        self._counter = 0
        self._session_id = uuid.uuid4().hex
        self.history = HistoryLedger()

    def id_for(self, doc) -> str:
        for doc_id, known in self._entries:
            if known == doc:
                return doc_id
        self._counter += 1
        doc_id = f"doc-{self._session_id}-{self._counter}"
        self._entries.append((doc_id, doc))
        return doc_id

    def open_documents(self) -> list[tuple[str, object]]:
        app = self._app()
        docs = list(app_documents(app))
        # clone() + Window.addView() creates a live document absent from documents().
        for window in app_windows(app):
            for view in window_views(window):
                doc = view.document()
                if doc is not None and not any(doc == known for known in docs):
                    docs.append(doc)
        for doc_id, doc in self._entries:
            if not any(doc == opened for opened in docs):
                self.history.discard(doc_id)
        self._entries = [(i, d) for i, d in self._entries if any(d == o for o in docs)]
        return [(self.id_for(d), d) for d in docs]

    def resolve(self, document_id: str | None) -> tuple[str, object]:
        open_docs = self.open_documents()
        if document_id is None:
            active = self._app().activeDocument()
            if active is None:
                raise OpError(protocol.NO_DOCUMENT,
                              "no active document; open an image in Krita first")
            return self.id_for(active), active
        if not isinstance(document_id, str) or not document_id:
            raise OpError(protocol.INVALID_PARAMS, "document_id must be a non-empty string")
        for doc_id, doc in open_docs:
            if doc_id == document_id:
                return doc_id, doc
        # A previously resolved target must never rebind to another document by name.
        if protocol.DOCUMENT_ID.fullmatch(document_id):
            raise OpError(protocol.DOCUMENT_CLOSED, "Original document is no longer open. Check status.")
        named = [(doc_id, doc) for doc_id, doc in open_docs
                 if doc.name() == document_id or doc.fileName() == document_id]
        if len(named) == 1:
            return named[0]
        if named:
            raise OpError(protocol.INVALID_PARAMS,
                          f"{len(named)} documents are named {document_id!r}; pass a document_id")
        raise OpError(protocol.DOCUMENT_CLOSED,
                      f"document {document_id} is not open (closed or unknown); "
                      "call status to list open documents")
