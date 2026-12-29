"""Start during plugin import; Krita does not always call Extension.setup."""
from __future__ import annotations

_REFS = None


def register() -> None:
    global _REFS
    if _REFS is not None:
        return
    from krita import Extension, Krita

    from .config import bridge_queue_limit
    from .dispatch import Dispatcher, RequestQueue
    from .documents import DocumentRegistry
    from .logging_setup import setup_logging
    from .modal import ModalGuard
    from .ops import OpContext, build_ops
    from .ops.session import static_hello_info
    from .ops.undo import NativeUndoCapacity
    from .qt_compat import QApplication, QCoreApplication, QTimer
    from .transport import BridgeTransport
    from .version import PLUGIN_VERSION

    log = setup_logging()
    app = Krita.instance()
    get_version = getattr(app, "version", None)
    krita_version = get_version() if callable(get_version) else ""
    undo_capacity = NativeUndoCapacity(app, QCoreApplication.instance(), install=False)
    modal_guard = ModalGuard(QApplication.activeModalWidget)
    ctx = OpContext(app=Krita.instance, documents=DocumentRegistry(Krita.instance),
                    plugin_version=PLUGIN_VERSION, process_events=QCoreApplication.processEvents,
                    undo_capacity=undo_capacity.lower_bound,
                    active_modal=QApplication.activeModalWidget)
    queue = RequestQueue(
        Dispatcher(build_ops(ctx)),
        limit=bridge_queue_limit(),
        modal_guard=modal_guard,
        blocked_hello=lambda _: static_hello_info(PLUGIN_VERSION, krita_version),
    )
    transport = BridgeTransport(queue)
    modal_timer = QTimer()
    modal_timer.setInterval(200)
    modal_timer.timeout.connect(queue.check_modal)
    serving = transport.start()
    if serving:
        undo_capacity.install()
        modal_timer.start(200)

    class KritaRelayExtension(Extension):
        def setup(self):
            pass

        def createActions(self, window):
            pass

    extension = KritaRelayExtension(app)
    app.addExtension(extension)
    notifier = app.notifier()
    notifier.setActive(True)
    notifier.applicationClosing.connect(modal_timer.stop)
    notifier.applicationClosing.connect(transport.stop)
    notifier.applicationClosing.connect(undo_capacity.close)
    _REFS = (transport, extension, notifier, undo_capacity, modal_timer)
    log.info("krita-relay bridge %s started (serving=%s, address=%s)",
             PLUGIN_VERSION, serving, transport.address)
