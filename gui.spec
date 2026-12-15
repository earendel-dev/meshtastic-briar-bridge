# -*- mode: python ; coding: utf-8 -*-
"""Package the GUI and portable native core without reading runtime account data."""
from pathlib import Path
from app_version import APP_NAME, VERSION
from tools.windows_version import version_info
import PySide6

root = Path(SPECPATH)
resources = [(str(root / name), str(Path(name).parent)) for name in
             ('README.md', 'NOTICE.md', 'LICENSE', 'data/tor_bundle.json',
              'data/tor_signing_key.asc', 'data/backend_bundle.json', 'data/runtime_manifest.json', 'data/icons/app.ico')]
for directory in ('vendor/runtime', 'vendor/briar', 'vendor/tor', 'licenses', 'data/fonts'):
    for file in sorted((root / directory).rglob('*')):
        if file.is_file():
            resources.append((str(file), str(file.relative_to(root).parent)))

a = Analysis([str(root / 'gui_boot.py')], pathex=[str(root)], binaries=[], datas=resources,
    hiddenimports=['meshtastic.serial_interface', 'meshtastic.ble_interface',
        'serial.tools.list_ports', 'pubsub.pub', 'websockets.asyncio.client',
        'cffi', '_cffi_backend', 'winrt.windows.devices.bluetooth',
        'winrt.windows.devices.bluetooth.genericattributeprofile',
        'winrt.windows.storage.streams'],
    hookspath=[], runtime_hooks=[], excludes=['tkinter', 'unittest', 'test'], noarchive=False)

# Dependency scanning sees the JRE's older private VC runtime while walking
# nested Java DLLs. It must not promote that copy to the Python/Qt DLL scope.
# Preserve the untouched JRE tree and select Qt's matching redistributables for
# the main executable. Windows Qt TLS uses Schannel; optional OpenSSL plugins
# must not pull unrelated DLLs from the build host's PATH into the release.
qt_directory = Path(PySide6.__file__).parent
runtime_names = {'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll',
                 'msvcp140_atomic_wait.dll', 'msvcp140_codecvt_ids.dll',
                 'vcruntime140.dll', 'vcruntime140_1.dll', 'concrt140.dll'}
filtered = []
for destination, source, kind in a.binaries:
    normalized = destination.replace('\\', '/').lower()
    if '/' not in normalized and (normalized == 'icuuc.dll' or normalized.startswith('icudt')):
        continue
    # The target is Windows 10/11, where UCRT belongs to the operating system.
    # Never promote Java's private UCRT/API-set shims into Qt/Python's scope.
    if '/' not in normalized and (normalized == 'ucrtbase.dll' or normalized.startswith('api-ms-win-crt-')):
        continue
    if '/' not in normalized and Path(source).resolve().is_relative_to(root / 'vendor/runtime'):
        continue
    if '/' not in normalized and normalized in runtime_names:
        continue
    if normalized in ('libssl-3-x64.dll', 'libcrypto-3-x64.dll') or normalized.endswith('/qopensslbackend.dll'):
        continue
    filtered.append((destination, source, kind))
for file in qt_directory.glob('*.dll'):
    if file.name.lower() in runtime_names:
        filtered.append((file.name, str(file), 'BINARY'))
a.binaries = filtered
from tools.startup_dots import StartupDots

pyz = PYZ(a.pure)
dots = StartupDots('data/icons/startup.png', a.binaries, a.datas, center='active')
exe = EXE(pyz, a.scripts, dots, dots.binaries, a.binaries, a.datas, [],
    name=APP_NAME, version=version_info(APP_NAME, VERSION), debug=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=True, icon=str(root / 'data/icons/app.ico'))
