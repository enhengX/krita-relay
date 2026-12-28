"""Per-operation evidence for native edits, independent of the undo ledger."""
from __future__ import annotations

from typing import NamedTuple

from ..node_wrappers import child_nodes
from .. import protocol
from . import undo
from .common import node_uuid


class Attachment(NamedTuple):
    parent_id: str
    node_id: str
    siblings: list[str]
    index: int
    kind: str
    history: tuple | None
    parent: object
    node: object


class WriteResult(dict):
    """Keep verified history outside the public result dictionary."""

    confirmed_undo_steps: int
    undo_steps_unknown: bool


_UNSET = object()


class WriteEffect:
    """Carry the verified prefix of one edit across multiple native actions."""

    def __init__(self, document_id):
        self.document_id = document_id
        self.phase = "prepare"
        self.created = []
        self.first_layer: Attachment | None = None
        self.steps = 0
        self.last_history = None
        self.history_conflict = False
        self.pending = self.applied = self.needs_mask = self.history_unknown = False

    def __enter__(self):
        return self

    def begin(self, phase):
        self.phase, self.pending = phase, True

    def __exit__(self, kind, error, traceback):
        if not isinstance(error, Exception):
            return False
        if not isinstance(error, protocol.OpError):
            error = protocol.OpError(protocol.OPERATION_FAILED, "Krita write failed")
        phase = (error.details or {}).get("phase", self.phase)
        # A preflight error on the second action cannot erase an earlier write.
        outcome = ("applied" if self.applied else "partial" if self.created
                   else "unknown" if self.pending else "not_applied")
        error.details = dict(document_id=self.document_id, phase=phase, outcome=outcome,
                             created_uuids=list(self.created), confirmed_undo_steps=self.steps,
                             last_action_unknown=self.pending,
                             undo_steps_unknown=self.history_unknown or self.pending)
        raise error from None

    def success(self, result) -> WriteResult:
        answer = result if isinstance(result, WriteResult) else WriteResult(result)
        answer.confirmed_undo_steps = self.steps
        answer.undo_steps_unknown = self.history_unknown
        return answer


def read_history(ctx, doc):
    try:
        state = undo.native_history(ctx.app(), doc)
        if state is not None and state[0] and state[1] != undo.top_command(ctx.app()):
            return None
        return state
    except Exception:
        return None


_history = read_history


def attachment_before(ctx, doc, parent, node, anchor, kind) -> Attachment:
    old = [node_uuid(n) for n in child_nodes(parent)]
    if anchor is None:
        index = len(old)
    else:
        anchor_parent = anchor.parentNode()
        anchor_id = node_uuid(anchor)
        if anchor_parent is None or node_uuid(anchor_parent) != node_uuid(parent) or anchor_id not in old:
            raise protocol.OpError(protocol.OPERATION_FAILED,
                                   "Placement anchor changed before attachment; inspect the layer tree")
        index = old.index(anchor_id) + 1
    return Attachment(node_uuid(parent), node_uuid(node), old, index, kind, _history(ctx, doc), parent, node)


def _observe(doc, snapshot: Attachment):
    stack, parents, matches = [doc.rootNode()], [], []
    while stack:
        item = stack.pop()
        uid = node_uuid(item)
        if uid == snapshot.parent_id:
            parents.append(item)
        if uid == snapshot.node_id:
            matches.append(item)
        stack.extend(child_nodes(item))
    observed = [node_uuid(n) for n in child_nodes(parents[0])] if len(parents) == 1 else None
    return observed, matches


def _matches(snapshot: Attachment, observed, matches):
    old, index = snapshot.siblings, snapshot.index
    if observed != old[:index] + [snapshot.node_id] + old[index:] or len(matches) != 1:
        return False
    # libkis can return different wrappers for the same underlying node and image.
    if matches[0] != snapshot.node or matches[0].type() != snapshot.kind:
        return False
    parent = matches[0].parentNode()
    return parent is not None and parent == snapshot.parent and node_uuid(parent) == snapshot.parent_id


def _expected_command(ctx, command: str) -> str:
    translate = getattr(ctx.app(), "krita_i18nc", None)
    return translate("(qtundo-format)", command) if translate else command


def _expected_add_layer(ctx) -> str:
    return _expected_command(ctx, "Add Layer")


def _command_probe(ctx, doc):
    if undo.active_target_view(ctx.app(), doc) is None:
        return None
    try:
        return ("command", undo.top_command(ctx.app()))
    except Exception:
        return None


def history_probe(ctx, doc, *, state=_UNSET):
    current = _history(ctx, doc) if state is _UNSET else state
    if current is not None:
        return ("cursor", current)
    return _command_probe(ctx, doc)


def _is_history_conflict(ctx, doc, before, after) -> bool:
    try:
        expected = _expected_add_layer(ctx)
        if not expected:
            return False
        if after is not None:
            if after[1] != expected or after[2] != after[0]:
                return True
            if before is not None:
                if after[0] > before[0] + 1 or after[0] < before[0]:
                    return True
                if after[0] == before[0]:
                    capacity = ctx.undo_capacity(doc) if ctx.undo_capacity is not None else 1
                    return before[0] < max(before[2], capacity)
            return False
        if before is not None:
            return True
        probe = _command_probe(ctx, doc)
        return probe is not None and probe[1] != expected
    except Exception:
        return False


def confirmed_command(ctx, doc, before, after, command: str) -> bool:
    if before is None or after is None or after[0] != before[0] + 1 or after[2] != after[0]:
        return False
    try:
        # At capacity a same-named write can evict an entry and still advance
        # the cursor by just one. Redo entries also prove a capacity floor.
        capacity = ctx.undo_capacity(doc) if ctx.undo_capacity is not None else 1
        if after[0] >= max(before[2], capacity):
            return False
        expected = _expected_command(ctx, command)
        return bool(expected) and after[1] == expected
    except Exception:
        return False


def _confirmed_add(ctx, doc, before, after):
    return confirmed_command(ctx, doc, before, after, "Add Layer")


def _live_document(ctx, doc, document_id):
    actual_id, current = ctx.documents.resolve(document_id)
    if actual_id != document_id or current != doc:
        raise protocol.OpError(protocol.DOCUMENT_CLOSED, "Original document changed")
    return current


def recheck_history(ctx, doc, effect: WriteEffect, *, phase="recheck_attachments", state=_UNSET):
    """Stop subsequent writes when history changes between attachment steps."""
    current = history_probe(ctx, doc, state=state)
    if effect.last_history is not None and current != effect.last_history:
        ctx.documents.history.for_document(effect.document_id).mark_unknown()
        effect.history_unknown = True
        effect.history_conflict = True
        effect.phase = phase
        raise protocol.OpError(
            protocol.OPERATION_FAILED,
            f"document {effect.document_id}: history changed during layer initialization. Inspect the document.",
        )
    effect.last_history = current


def recheck_layer(ctx, doc, effect: WriteEffect, *, lowered=False):
    """A second native action and view restoration can dispatch user edits."""
    effect.phase = "recheck_attachments"
    doc = _live_document(ctx, doc, effect.document_id)
    first = effect.first_layer
    if lowered:
        first = first._replace(index=0)
    if not _matches(first, *_observe(doc, first)):
        ctx.documents.history.for_document(effect.document_id).mark_unknown()
        effect.history_unknown = True
        raise protocol.OpError(protocol.OPERATION_FAILED,
                               "Result layer changed during the edit. Inspect the layer tree.")


def verify_attachment(ctx, doc, effect: WriteEffect, snapshot: Attachment, accepted) -> tuple | None:
    """Check the live document tree and return only an attributable native entry."""
    current = _live_document(ctx, doc, effect.document_id)
    observed, matches = _observe(current, snapshot)
    after = _history(ctx, current)
    clean_reject = (accepted is False and not matches and observed == snapshot.siblings and snapshot.history == after)
    if clean_reject and snapshot.history is None and after is None and effect.last_history is not None:
        clean_reject = _command_probe(ctx, current) == effect.last_history
    if clean_reject:
        effect.pending = False
        raise protocol.OpError(protocol.OPERATION_FAILED, "Krita rejected the attachment")
    if not accepted or not _matches(snapshot, observed, matches):
        ctx.documents.history.for_document(effect.document_id).mark_unknown()
        raise protocol.OpError(protocol.OPERATION_FAILED, "Cannot verify attachment. Inspect the layer tree.")
    effect.created.append(snapshot.node_id)
    effect.pending = False
    confirmed = _confirmed_add(ctx, current, snapshot.history, after)
    if confirmed:
        effect.steps += 1
    else:
        effect.history_unknown = True
        if _is_history_conflict(ctx, current, snapshot.history, after):
            effect.history_conflict = True
    effect.last_history = history_probe(ctx, current, state=after)
    if effect.phase == "attach_layer":
        effect.first_layer = snapshot
    elif effect.phase == "attach_source_mask":
        recheck_layer(ctx, current, effect)
        effect.applied = True
    elif effect.phase == "attach_filter_mask":
        effect.applied = True
    return after if confirmed else None
