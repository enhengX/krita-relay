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
    from .ops import OpContext, build_ops
    from .ops.undo import NativeUndoCapacity
    from .qt_compat import QCoreApplication
    from .transport import BridgeTransport
    from .version import PLUGIN_VERSION

    log = setup_logging()
    app = Krita.instance()
    undo_capacity = NativeUndoCapacity(app, QCoreApplication.instance(), install=False)
    ctx = OpContext(app=Krita.instance, documents=DocumentRegistry(Krita.instance),
                    plugin_version=PLUGIN_VERSION, process_events=QCoreApplication.processEvents,
                    undo_capacity=undo_capacity.lower_bound)
    transport = BridgeTransport(RequestQueue(Dispatcher(build_ops(ctx)), limit=bridge_queue_limit()))
    serving = transport.start()
    if serving:
        undo_capacity.install()

    class KritaRelayExtension(Extension):
        def setup(self):
            pass

        def createActions(self, window):
            pass

    extension = KritaRelayExtension(app)
    app.addExtension(extension)
    notifier = app.notifier()
    notifier.setActive(True)
    notifier.applicationClosing.connect(transport.stop)
    notifier.applicationClosing.connect(undo_capacity.close)
    _REFS = (transport, extension, notifier, undo_capacity)
    log.info("krita-relay bridge %s started (serving=%s, address=%s)",
             PLUGIN_VERSION, serving, transport.address)
