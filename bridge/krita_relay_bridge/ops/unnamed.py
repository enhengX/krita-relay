"""Per-document history confirmed by Bridge writes and undo/redo."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
import json

from ..node_wrappers import child_nodes
from .selection import selection_default_pixel


@dataclass
class HistoryToken:
    id: int
    kind: str
    expected_command: str
    state_fingerprint: tuple
    before_fingerprint: tuple | None = None

    def expected_fingerprint(self, direction: str) -> tuple | None:
        return self.state_fingerprint if direction == "undo" else self.before_fingerprint

    def matches(self, direction: str, fingerprint: tuple | None, command: str | None) -> bool:
        expected = self.expected_fingerprint(direction)
        return fingerprint is not None and fingerprint == expected and command == self.expected_command


@dataclass
class DocumentHistory:
    next_token: int = 1
    undo: deque = field(default_factory=deque)
    redo: deque = field(default_factory=deque)
    unknown_undo: bool = False
    unknown_redo: bool = False
    redo_undo_command: str | None = None
    confirmed_cursor: int | None = None

    def sync_cursor(self, native, *, written=False):
        if written:
            self.confirmed_cursor = native[0] if native is not None else None
        if native is None:
            return
        cursor, _, count = native
        for entries, available in ((self.undo, cursor), (self.redo, count - cursor)):
            while len(entries) > available:
                entries.popleft()
        if not self.redo:
            self.redo_undo_command = None

    def mark_unknown(self):
        self.undo.clear()
        self.redo.clear()
        self.unknown_undo = self.unknown_redo = True
        self.redo_undo_command = None
        self.confirmed_cursor = None


class HistoryLedger:
    def __init__(self):
        self._documents = {}

    def for_document(self, document_id):
        return self._documents.setdefault(document_id, DocumentHistory())

    def discard(self, document_id):
        self._documents.pop(document_id, None)

    def record_write(self, document_id, command, fingerprint):
        history = self.for_document(document_id)
        history.redo.clear()
        history.unknown_redo = False
        history.redo_undo_command = None
        if command is None or fingerprint is None:
            history.mark_unknown()
            return
        token = HistoryToken(history.next_token, "named" if command else "unnamed",
                             command, fingerprint)
        history.next_token += 1
        history.undo.append(token)


def state_fingerprint(doc):
    def node_tree(node):
        return (node.uniqueId().toString(), node.type(), node.blendingMode(),
                tuple(node_tree(child) for child in child_nodes(node)))

    selection = doc.selection()
    bounds = None if selection is None else (selection.x(), selection.y(),
                                              selection.width(), selection.height(),
                                              selection_default_pixel(selection))
    tree_digest = sha256(json.dumps(node_tree(doc.rootNode())).encode("ascii")).digest()
    return (doc.width(), doc.height(), tree_digest, bounds)
