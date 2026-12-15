"""Helper processes started by the bridge: hidden in the window, shown in the console.

The bridge asks Windows for adapter descriptions with a short PowerShell
call.  A windowed build has no console of its own, so Windows would open a
black window for that helper right over the owner's window.  The console
build keeps it visible: there a helper's window is part of what the owner
sees while the bridge works.

The switch is set by the entry point (``gui.main``), never by the library,
so the same ``bridge`` module behaves correctly in both builds.
"""

from __future__ import annotations

import os
from pathlib import PureWindowsPath
import subprocess

# Windows: the child gets no console window at all.
CREATE_NO_WINDOW = 0x08000000

_hidden = False


def set_hidden(on: bool) -> None:
    """Hide (windowed build) or show (console build) helper windows."""
    global _hidden
    _hidden = bool(on)


def is_hidden() -> bool:
    """Report whether a subprocess request suppresses a visible Windows console."""
    return _hidden


def system_powershell() -> str:
    """Resolve Windows PowerShell from the operating system directory."""
    import ctypes

    path = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(path, len(path))
    directory = PureWindowsPath(path.value)
    if not 0 < length < len(path) or not directory.is_absolute():
        raise OSError('Cannot resolve the Windows system directory')
    return str(directory / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')


def hide_options() -> dict:
    """Keyword arguments for ``subprocess`` that keep a helper off screen.

    Empty unless a windowed build asked for it: on other systems and in the
    console build the call must look exactly as it always did.
    """
    if os.name != "nt" or not _hidden:
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": CREATE_NO_WINDOW, "startupinfo": info}
