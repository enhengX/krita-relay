"""Krita-side plugin for krita-relay. Starts only inside Krita; importing in unit tests is a no-op."""
try:
    import krita  # noqa: F401 — present only inside Krita runtime
except ImportError:
    pass
else:
    try:
        from .plugin import register

        register()
    except Exception as e:  # noqa: BLE001 — startup failure must remain visible
        import sys
        import traceback

        import logging

        log = logging.getLogger("krita_relay_bridge")
        try:
            if not log.handlers:
                from .logging_setup import setup_logging

                setup_logging()
        except Exception:  # noqa: BLE001 — logging failure must not hide the original error
            pass
        log.exception("plugin failed to start")
        print(f"[krita-relay] plugin failed to start: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
