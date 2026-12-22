"""The closed bridge wire operation registry."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from ..dispatch import Op
if TYPE_CHECKING:
    from ..documents import DocumentRegistry


def _no_events() -> None:
    pass


@dataclass
class OpContext:
    app: Callable[[], object]
    documents: DocumentRegistry
    plugin_version: str
    process_events: Callable[[], None] = _no_events
    undo_capacity: Callable[[object], float] | None = None
    confine_cache_paths: bool = True


def build_ops(ctx: OpContext) -> dict[str, Op]:
    from . import annotate, files, fill, filters, geometry, pixels, render, session, undo

    ops = {}
    for module in (session, render, geometry, filters, pixels, fill, undo, files, annotate):
        ops.update(module.ops(ctx))
    return ops
