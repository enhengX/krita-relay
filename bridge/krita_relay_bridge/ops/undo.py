"""Native undo/redo actions and view-synchronized history confirmation."""
from __future__ import annotations

import contextlib
import logging
import math
import time

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QListView

from .. import protocol
from ..dispatch import OpError
from ..node_wrappers import app_documents, app_windows, window_views
from ..qt_compat import QAbstractItemModel, QApplication, QModelIndex, Qt
from . import _no_events
from .unnamed import state_fingerprint

MAX_STEPS = 50
MOVE_SETTLE_SECONDS = 1.0
KIS_NODE_MODEL_ACTIVE_ROLE = Qt.UserRole + 1

log = logging.getLogger("krita_relay_bridge")
_warned = False


class NativeUndoCapacity(QObject):
    """Bound capacity from live Qt stacks where the history model exposes no stack pointer."""

    def __init__(self, app, qt_app, *, install: bool = True):
        super().__init__()
        self._app = app
        self._qt_app = qt_app
        self._installed = False
        self.preexisting = self._live_documents()
        self.stacks = {}
        if install:
            self.install()

    def _live_documents(self) -> list:
        return [*app_documents(self._app),
                *(view.document() for window in app_windows(self._app) for view in window_views(window))]

    def install(self) -> None:
        if not self._installed and self._qt_app is not None:
            self._qt_app.installEventFilter(self)
            self._installed = True

    def close(self) -> None:
        if self._installed and self._qt_app is not None:
            self._qt_app.removeEventFilter(self)
            self._installed = False
        self.stacks.clear()
        self.preexisting.clear()

    def eventFilter(self, receiver, event):
        if event.type() == QEvent.ChildAdded and receiver.inherits("KisDocument"):
            key = id(receiver)
            if key not in self.stacks:
                self.stacks[key] = receiver
                receiver.destroyed.connect(lambda: self.stacks.pop(key, None))
        return False

    def lower_bound(self, doc):
        if self.preexisting:
            live = self._live_documents()
            self.preexisting = [existing for existing in self.preexisting if any(existing == open_doc for open_doc in live)]
        if not self.stacks or any(existing == doc for existing in self.preexisting):
            return 1
        capacity = math.inf
        for document in self.stacks.values():
            stack = next((child for child in document.children() if child.inherits("KUndo2QStack")), None)
            if stack is None:
                return 1
            limit = stack.property("undoLimit")
            if type(limit) is not int or limit < 0:
                return 1
            if limit:
                capacity = min(capacity, limit)
        return capacity


def template(app, which: str) -> str:
    """Return the localized action template string, e.g. 'Undo %1'."""
    english = f"{which} %1"
    i18n = getattr(app, "krita_i18n", None)
    text = i18n(english) if i18n is not None else english
    marker = "(I18N_ARGUMENT_MISSING)"
    return text.rstrip()[:-len(marker)].rstrip() if text.rstrip().endswith(marker) else text


def _require_action(app, action_name: str):
    action = app.action(action_name)
    if action is None:
        raise OpError(protocol.OPERATION_FAILED, f"Krita action {action_name} is unavailable")
    return action


def _side(app, action_name: str, which: str) -> dict:
    global _warned
    text = _require_action(app, action_name).text()
    prefix, _, suffix = template(app, which).partition("%1")
    if text.startswith(prefix) and text.endswith(suffix) and len(text) >= len(prefix) + len(suffix):
        command = text[len(prefix):len(text) - len(suffix)].strip()
        if command:
            return {"available": True, "command": command, "text": text}
        return {"available": False, "command": "", "text": text}
    if not _warned:
        _warned = True
        log.warning("unexpected %s action text %r (template %r); assuming available",
                    action_name, text, template(app, which))
    command = text.strip()
    return {"available": True, "command": command, "text": text}


def _is_canvas_widget(widget):
    return widget is not None and (widget.inherits("KisQPainterCanvas") or widget.inherits("KisOpenGLCanvas2"))


def _sync_tool_canvas(qwindow):
    """Emit focusChanged for KisCanvasController's canvas focus proxy when needed."""
    qt_app = QApplication.instance()
    if not isinstance(qt_app, QApplication):
        return
    canvas = qwindow.focusWidget()
    if not _is_canvas_widget(canvas):
        central = qwindow.centralWidget()
        canvas = central.focusWidget() if central is not None else None
    if _is_canvas_widget(canvas) and (not qwindow.isActiveWindow() or qt_app.focusWidget() != canvas):
        qt_app.focusChanged.emit(None, canvas)


def _read_dock(window, name, kind, read):
    """Read one known Krita docker afresh. Fall back if a plugin or Qt wrapper changed."""
    try:
        docks = [dock for dock in window.dockers() if dock.objectName() == name]
        if len(docks) == 1 and docks[0].inherits(kind):
            return read(docks[0])
    except (AttributeError, RuntimeError, TypeError):
        pass
    return None


def _layer_dock_model(dock):
    # Krita 5 parents its KisNodeModel directly to the LayerBox.
    models = [child for child in dock.children() if isinstance(child, QAbstractItemModel)
              and child.metaObject().className() == "KisNodeModel"]
    return models[0] if len(models) == 1 else None


def _layer_model(window, qwindow):
    model = _read_dock(window, "KisLayerBox", "LayerBox", _layer_dock_model)
    if model is None:
        model = next((item for item in qwindow.findChildren(QAbstractItemModel)
                      if item.metaObject().className() == "KisNodeModel"), None)
    return model


def flush_layer_updates(app, doc, view):
    """Finish pending layer notifications before the target view can be detached."""
    try:
        if active_target_view(app, doc) != view:
            return
        # libkis Document::activeNode forces delivery of synchronized node
        # changes that ordinary processEvents() can defer until the next turn.
        doc.activeNode()
        if active_target_view(app, doc) != view:
            return
        window = _active_window(app)
        model = _layer_model(window, window.qwindow())
        # Krita 5.3.5 keeps queued nodes after detaching its index converter.
        # Run the same Qt slot now, while the model still has a live root.
        flush = getattr(model, "processUpdateQueue", None)
        if callable(flush) and model.rowCount() > 0:
            flush()
    except (AttributeError, RuntimeError, TypeError):
        log.debug("Cannot flush the current Krita layer model", exc_info=True)


def _sync_active_layer(window, doc):
    """Clear stale KoSelection state, align the tool canvas, and reselect the active node."""
    get_qwindow = getattr(window, "qwindow", None)
    if get_qwindow is None or (qwindow := get_qwindow()) is None:
        return
    model = _layer_model(window, qwindow)
    if model is None:
        return
    active = doc.activeNode()
    model.setData(QModelIndex(), False, KIS_NODE_MODEL_ACTIVE_ROLE)
    _sync_tool_canvas(qwindow)
    if active is not None:
        doc.setActiveNode(active)


def _active_window(app):
    get_window = getattr(app, "activeWindow", None)
    window = get_window() if get_window is not None else None
    return window if window is not None else next(iter(app_windows(app)), None)


def sync_active_view(app):
    """Rebind current canvas and active node without switching views or pumping events."""
    window = _active_window(app)
    active_doc = app.activeDocument()
    if window is not None and active_doc is not None:
        _sync_active_layer(window, active_doc)


def require_single_view(app, doc):
    window = _active_window(app)
    matches = [view for candidate in app_windows(app) for view in window_views(candidate) if view.document() == doc]
    if len(matches) != 1 or not any(view.document() == doc for view in window_views(window)):
        raise OpError(protocol.OPERATION_FAILED, "native layer movement needs exactly one target view in the current window")


def active_target_view(app, doc):
    window = _active_window(app)
    view = window.activeView() if window is not None else None
    return view if view is not None and view.document() == doc and app.activeDocument() == doc else None


def _undo_cursor(view):
    if view is not None and view.inherits("KisUndoView"):
        model, index = view.model(), view.currentIndex()
        if model is not None and index.isValid() and 0 <= index.row() < model.rowCount():
            return index.row(), model.index(index.row(), 0).data(Qt.DisplayRole), model.rowCount() - 1
    return None


def native_history(app, doc):
    if active_target_view(app, doc) is None:
        return None
    window = _active_window(app)
    qwindow = window.qwindow()
    if qwindow is None:
        return None
    # Krita 5 mounts the undo view as the History docker's widget. Resolve it
    # afresh after every event pump, without walking every widget in the UI.
    state = _read_dock(window, "History", "HistoryDock", lambda dock: _undo_cursor(dock.widget()))
    if state is not None:
        return state
    for view in qwindow.findChildren(QListView):
        state = _undo_cursor(view)
        if state is not None:
            return state
    return None


def check_deadline(deadline_mono, doc_id, confirmed):
    if deadline_mono is None:
        return
    try:
        protocol.remaining(deadline_mono)
    except OpError as error:
        raise OpError(protocol.TIMEOUT, f"document {doc_id}: deadline expired; {confirmed} confirmed step(s); "
                                       "observe the fixed target before retrying") from error


def move_deadline(deadline_mono):
    return deadline_mono if deadline_mono is not None else protocol.monotonic() + 30


def move_baseline(ctx, doc_id, doc, deadline, remaining, confirmed=0, *, preceding_writes=0, capacity_floor=0):
    state = native_history(ctx.app(), doc)
    if state is None:
        raise OpError(protocol.OPERATION_FAILED,
                      f"document {doc_id}: native undo cursor unavailable; {confirmed} confirmed step(s)")
    cursor, _, count = state
    observed_capacity = ctx.undo_capacity(doc) if ctx.undo_capacity is not None else 1
    proven_capacity = max(count, observed_capacity, capacity_floor)
    required = remaining + preceding_writes
    if cursor + required > proven_capacity:
        raise OpError(protocol.OPERATION_FAILED,
                      f"document {doc_id}: native undo capacity cannot guarantee {required} new step(s) "
                      f"at cursor {cursor} without evicting history; {confirmed} confirmed step(s)")
    if deadline - protocol.monotonic() < remaining * MOVE_SETTLE_SECONDS:
        raise OpError(protocol.TIMEOUT,
                      f"document {doc_id}: insufficient time before native layer movement; "
                      f"{confirmed} confirmed step(s); observe the fixed target before retrying")
    return cursor, proven_capacity


def confirm_move(ctx, doc_id, doc, action, deadline, position_matches, capacity_floor, *, before_trigger=None):
    app = ctx.app()
    translate = getattr(app, "krita_i18nc", None)
    command = "Lower Nodes"
    if translate is not None:
        command = translate("(qtundo-format)", command)

    def unknown(code, reason):
        ctx.documents.history.for_document(doc_id).mark_unknown()
        return OpError(code, f"document {doc_id}: {reason}; native move outcome unknown; "
                             "observe the fixed target before retrying")

    baseline, _ = move_baseline(ctx, doc_id, doc, deadline, remaining=1, confirmed=1, capacity_floor=capacity_floor)
    try:
        if before_trigger is not None:
            before_trigger()
        action.trigger()
        doc.waitForDone()
        while protocol.monotonic() < deadline:
            ctx.process_events()
            if protocol.monotonic() >= deadline:
                break
            state = native_history(app, doc)
            if protocol.monotonic() >= deadline:
                break
            if state is not None and state[0] != baseline:
                cursor, native_command, _ = state
                matches = (cursor == baseline + 1 and native_command == command and position_matches())
                current_command = top_command(app)
                fingerprint = safe_fingerprint(doc) if matches and current_command == command else None
                if protocol.monotonic() >= deadline:
                    break
                if not matches:
                    raise unknown(protocol.OPERATION_FAILED, "unexpected undo entry or layer position")
                if fingerprint is not None:
                    ctx.documents.history.record_write(doc_id, command, fingerprint)
                    ctx.documents.history.for_document(doc_id).sync_cursor(state, written=True)
                    return command
            time.sleep(max(0, min(0.005, deadline - protocol.monotonic())))
    except OpError:
        raise
    except Exception as error:
        raise unknown(protocol.OPERATION_FAILED, str(error)) from error
    raise unknown(protocol.TIMEOUT, "deadline reached after triggering the native move")


@contextlib.contextmanager
def document_in_front(app, doc, process_events=_no_events, *,
                      sync_current=False, sync_on_switch=True):
    """Temporarily activate doc's view in the active window and restore on exit."""
    window = _active_window(app)
    if app.activeDocument() == doc:
        if sync_current:
            _sync_active_layer(window, doc)
        yield
        return

    views = window_views(window) if window is not None else ()
    view = next((candidate for candidate in views if candidate.document() == doc), None)
    if view is not None:
        prev = window.activeView()
        try:
            window.showView(view)
            process_events()
            if app.activeDocument() == doc:
                if sync_on_switch:
                    _sync_active_layer(window, doc)
                yield
                return
        finally:
            if prev is not None:
                window.showView(prev)
                process_events()
                prev_doc = prev.document()
                if sync_on_switch and prev_doc is not None and app.activeDocument() == prev_doc:
                    _sync_active_layer(window, prev_doc)
    if view is not None or any(candidate.document() == doc for other in app_windows(app) for candidate in window_views(other)):
        raise OpError(protocol.OPERATION_FAILED,
                      "the document is open in another Krita window; bring that window to the front and retry")
    raise OpError(protocol.OPERATION_FAILED,
                  "the document is not shown in any Krita window; undo/redo need an open view")


def top_command(app) -> str:
    """Return the active document's undo command name, or '' when empty or unnamed (e.g. setSelection)."""
    return _side(app, "edit_undo", "Undo")["command"]


def _state(app, history, fingerprint, native) -> dict:
    history.sync_cursor(native)
    result = {"undo": _side(app, "edit_undo", "Undo"),
              "redo": _side(app, "edit_redo", "Redo")}
    if history.redo and result["undo"]["command"] != history.redo_undo_command:
        history.redo.clear()
        history.unknown_redo = True
        history.redo_undo_command = None
    for direction in ("undo", "redo"):
        tokens = getattr(history, direction)
        side = result[direction]
        if native is not None and native[0] == (0 if direction == "undo" else native[2]):
            side.update(available=False, command="")
            continue
        if not tokens:
            if getattr(history, f"unknown_{direction}") and not side["available"]:
                side["command"] = None
                side["note"] = "history ownership is unknown"
            continue
        token = tokens[-1]
        expected = token.expected_fingerprint(direction)
        if native is None and not side["available"]:
            side.update(command=None, note="native undo cursor unavailable; history ownership is unknown")
        elif (native is not None and not side["available"] and history.confirmed_cursor != native[0]):
            history.mark_unknown()
            side.update(command=None, note="native cursor changed; history ownership is unknown")
        elif token.matches(direction, fingerprint, side["command"]):
            side["available"] = True
        else:
            if fingerprint is None or (fingerprint != expected and
                                       (not side["available"] or side["command"] == token.expected_command)):
                history.mark_unknown()
            if not side["available"]:
                side["command"] = None
            side["note"] = "history ownership is unknown"
    return result


def safe_fingerprint(doc):
    try:
        return state_fingerprint(doc)
    except Exception:
        log.debug("state_fingerprint failed", exc_info=True)
        return None


def _steps(params) -> int:
    steps = params.get("steps", 1)
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= MAX_STEPS:
        raise OpError(protocol.INVALID_PARAMS,
                      f"steps must be an integer between 1 and {MAX_STEPS}")
    return steps


def _require_target(app, doc, doc_id, history, performed, *, pending=False):
    view = active_target_view(app, doc)
    if view is None:
        detail = ""
        if pending:
            history.mark_unknown()
            detail = "; last action outcome unknown"
        raise OpError(protocol.OPERATION_FAILED, f"document {doc_id}: active view changed; "
                                                  f"{performed} confirmed step(s){detail}")
    return view


def _step_confirmed(app, doc, direction, baseline, sides, fingerprint):
    if baseline is not None:
        current = native_history(app, doc)
        delta = -1 if direction == "undo" else 1
        return current is not None and current[0] == baseline[0] + delta
    # Without a cursor, the named command must appear on the opposite menu.
    opposite = "redo" if direction == "undo" else "undo"
    command = sides[direction]["command"]
    other = _side(app, f"edit_{opposite}", opposite.title())["command"]
    return other == command and (other != sides[opposite]["command"]
                                 or _side(app, f"edit_{direction}", direction.title())["command"] != command
                                 or safe_fingerprint(doc) != fingerprint)


def ops(ctx) -> dict:
    def state(params):
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        app = ctx.app()
        with document_in_front(app, doc, ctx.process_events):
            history = ctx.documents.history.for_document(doc_id)
            _require_target(app, doc, doc_id, history, 0)
            return {"document_id": doc_id, **_state(app, history, safe_fingerprint(doc), native_history(app, doc))}

    def run(action_name: str, which: str):
        def op(params, *, deadline_mono=None):
            steps = _steps(params)
            doc_id, doc = ctx.documents.resolve(params.get("document_id"))
            app = ctx.app()
            performed = 0
            with document_in_front(app, doc, ctx.process_events, sync_current=True):
                history = ctx.documents.history.for_document(doc_id)
                direction = "undo" if which == "Undo" else "redo"
                source = getattr(history, direction)
                target = history.redo if direction == "undo" else history.undo
                doc.waitForDone()
                for _ in range(steps):
                    _require_target(app, doc, doc_id, history, performed)
                    baseline = native_history(app, doc)
                    fingerprint = safe_fingerprint(doc)
                    sides = _state(app, history, fingerprint, baseline)
                    side = sides[direction]
                    if not side["available"]:
                        break
                    token = source[-1] if source else None
                    known = token is not None and token.matches(direction, fingerprint, side["command"])
                    action = _require_action(app, action_name)
                    view = _require_target(app, doc, doc_id, history, performed)
                    check_deadline(deadline_mono, doc_id, performed)
                    try:
                        action.trigger()
                        doc.waitForDone()
                        _require_target(app, doc, doc_id, history, performed, pending=True)
                        # Deliver size and projection events before the next geometry change.
                        ctx.process_events()
                    finally:
                        # Restoring a selection can queue layer changes even if
                        # the action fails before the history cursor is confirmed.
                        flush_layer_updates(app, doc, view)
                    _require_target(app, doc, doc_id, history, performed, pending=True)
                    if not _step_confirmed(app, doc, direction, baseline, sides, fingerprint):
                        history.mark_unknown()
                        raise OpError(protocol.OPERATION_FAILED, f"document {doc_id}: could not verify {direction}; "
                                      f"{performed} confirmed step(s); last action outcome unknown")
                    performed += 1
                    if baseline is not None:
                        history.confirmed_cursor = baseline[0] + (-1 if direction == "undo" else 1)
                    if known:
                        token = source.pop()
                        current = safe_fingerprint(doc)
                        if direction == "undo":
                            token.before_fingerprint = current
                        target.append(token)
                        if current is None or (direction == "redo" and current != token.state_fingerprint):
                            history.mark_unknown()
                    elif source:
                        current = safe_fingerprint(doc)
                        next_side = _side(app, action_name, which)
                        if not source[-1].matches(direction, current, next_side["command"]):
                            history.mark_unknown()
                    if history.redo:
                        history.redo_undo_command = _side(app, "edit_undo", "Undo")["command"]
                    else:
                        history.redo_undo_command = None
                    check_deadline(deadline_mono, doc_id, performed)
                _require_target(app, doc, doc_id, history, performed)
                return {"document_id": doc_id, "performed": performed,
                        **_state(app, history, safe_fingerprint(doc), native_history(app, doc))}
        return op

    return {"undo.state": state, "undo.undo": run("edit_undo", "Undo"), "undo.redo": run("edit_redo", "Redo")}
