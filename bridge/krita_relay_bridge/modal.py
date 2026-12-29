"""Pure-Python modal dialog guard; no Qt or Krita imports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import protocol

MODAL_OPEN_MESSAGE = (
    "Krita has an open modal dialog; close it in Krita before retrying or inspect the document."
)
MODAL_UNKNOWN_MESSAGE = (
    "Krita opened a modal dialog while executing this request; the outcome is unknown. "
    "Close the dialog in Krita and inspect the document before retrying."
)
MODAL_READ_UNKNOWN_MESSAGE = (
    "Krita opened a modal dialog while executing this request. Close the dialog in Krita and retry."
)


@dataclass
class ActiveRequest:
    request_id: object
    op: object
    document_id: str | None
    before_modal: object
    deliver_once: Callable[[dict], object]
    blocked: bool = False


class ModalGuard:
    """Observe active modal widgets without clicking, closing, or leaking dialog text."""

    def __init__(self, active_modal: Callable[[], object]):
        self._active_modal = active_modal
        self.current: ActiveRequest | None = None

    def _observe(self) -> object:
        try:
            return self._active_modal()
        except Exception:
            return None

    def is_open(self) -> bool:
        return self._observe() is not None

    def begin(self, request_id, op, document_id: str | None, deliver_once: Callable[[dict], object]) -> ActiveRequest:
        self.current = ActiveRequest(request_id, op, document_id, self._observe(), deliver_once)
        return self.current

    def end(self) -> None:
        self.current = None

    def modal_blocking_current(self) -> bool:
        cur = self.current
        if cur is None:
            return False
        modal = self._observe()
        if modal is None or modal is cur.before_modal:
            return False
        if not cur.blocked:
            cur.blocked = True
            if cur.op is not None:
                if cur.op in protocol.WRITE_OPS:
                    cur.deliver_once(protocol.failure(
                        cur.request_id,
                        protocol.BUSY,
                        MODAL_UNKNOWN_MESSAGE,
                        details={
                            "outcome": "unknown",
                            "phase": "modal_open",
                            "reason": "modal_open",
                            "document_id": cur.document_id,
                            "last_action_unknown": True,
                            "undo_steps_unknown": True,
                        },
                    ))
                else:
                    cur.deliver_once(protocol.failure(
                        cur.request_id,
                        protocol.BUSY,
                        MODAL_READ_UNKNOWN_MESSAGE,
                        details={
                            "outcome": "not_applied",
                            "phase": "modal_open",
                            "reason": "modal_open",
                        },
                    ))
        return True

    @staticmethod
    def reject_not_applied(request_id, *, document_id: str | None = None) -> dict:
        return protocol.failure(
            request_id,
            protocol.BUSY,
            MODAL_OPEN_MESSAGE,
            details={
                "outcome": "not_applied",
                "phase": "modal_guard",
                "reason": "modal_open",
                "document_id": document_id,
            },
        )
