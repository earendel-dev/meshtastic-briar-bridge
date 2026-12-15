"""Dismiss the optional Windows one-file startup indicator at the first usable UI."""
import os


def finish_startup():
    """Close the bootloader window once, including on tray and dialog launches."""
    if not os.environ.get('_PYI_SPLASH_IPC'):
        return
    try:
        import pyi_splash
        pyi_splash.close()
    except (ImportError, OSError, RuntimeError):
        # A suppressed or already closed indicator must never block the client.
        pass
