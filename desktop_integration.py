"""Windows desktop integration, with no device or network side effects."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys


def set_login_start(enabled, profile_directory):
    """Install or remove the current-user Windows login startup entry."""
    if os.name != 'nt':
        if enabled:
            raise OSError('Start at login requires Windows')
        return
    import winreg
    executable = Path(sys.executable)
    if getattr(sys, 'frozen', False):
        args = [str(executable), '--minimized']
    else:
        windowless = executable.with_name('pythonw.exe')
        args = [str(windowless if windowless.exists() else executable),
                str(Path(__file__).resolve().parent / 'gui_boot.py'), '--minimized']
    # An explicit absolute profile prevents a login launch in System32 from
    # starting a different identity/configuration.
    args.extend(['--profile', str(Path(profile_directory).resolve())])
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
        if enabled:
            winreg.SetValueEx(key, 'MeshBriarBridge', 0, winreg.REG_SZ, subprocess.list2cmdline(args))
        else:
            try:
                winreg.DeleteValue(key, 'MeshBriarBridge')
            except FileNotFoundError:
                pass


def on_ac_power():
    """Read Windows power status without changing battery or lid policy."""
    if os.name != 'nt':
        return False

    class PowerStatus(ctypes.Structure):
        _fields_ = [('ac', wintypes.BYTE), ('flags', wintypes.BYTE),
                    ('percent', wintypes.BYTE), ('reserved', wintypes.BYTE),
                    ('remaining', wintypes.DWORD), ('full', wintypes.DWORD)]

    status = PowerStatus()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)) and status.ac == 1)
