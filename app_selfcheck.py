"""Exercise packaged Qt and native resources in an isolated disposable account."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time


def run(destination: Path):
    """Check real packaged startup and shutdown without reading the user's normal profile."""
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from app_profile import AppProfile
    from briar_backend import verify_assets
    from gui.window import MainWindow
    from app_version import VERSION
    from build_info import SOURCE_DIGEST
    from shiboken6 import isValid
    from gui.remote_contact_dialog import MESSAGES

    root = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    report = dict(version=VERSION, source_digest=SOURCE_DIGEST, success=False, checks=[])
    app = QApplication([])
    QFontDatabase.addApplicationFont('C:/Windows/Fonts/consola.ttf')
    app.setFont(QFont('Consolas', 10))
    from gui.nearby import decode_qr
    from gui.qr import payload_qr
    import base64
    window = profile = None
    with tempfile.TemporaryDirectory(prefix='MeshBriarCheck-') as directory:
        try:
            verify_assets(root)
            report['checks'].append('component_integrity')
            from radio_shared import self_check as shared_radio_check
            shared_radio_check()
            report['checks'].append('shared_radio_ipc_no_rf')
            from radio_ble import RadioBLEInterface, windows_pairing_state
            from winrt.windows.devices.enumeration import DevicePairingResultStatus
            if not callable(windows_pairing_state) or not callable(RadioBLEInterface) or not hasattr(DevicePairingResultStatus, 'PAIRED'):
                raise RuntimeError('radio_transport_import_failed')
            report['checks'].append('radio_transport_imports')
            sample = bytes(range(256))
            if decode_qr(payload_qr(sample, 600).toImage()) != base64.b64encode(sample).decode('ascii'):
                raise RuntimeError('binary_qr_failed')
            report['checks'].append('native_binary_qr')
            profile = AppProfile(Path(directory) / 'profile')
            profile.load()
            profile.values.update(lan=False, bluetooth=False, internet=False, tor_auto_update=False)
            profile.save()
            window = MainWindow(root, profile)
            deadline = time.monotonic() + 130
            while not window._ready and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if not window._ready:
                raise RuntimeError('native_readiness_failed')
            report['checks'].append('native_core_started')
            if window.tabs.count() != 9:
                raise RuntimeError('tab_count_failed')
            for index in range(window.tabs.count()):
                window.tabs.setCurrentIndex(index)
                app.processEvents()
            report['checks'].append('qt_cards')
            remote_link = 'briar://' + base64.b32encode(b'\x00' + bytes(range(1, 33))).decode().lower().rstrip('=')
            window._add_contact()
            dialog = window._remote_contact_dialog
            dialog.link.setText(remote_link)
            dialog.alias.setText('Packaged contact check')
            dialog.add.click()
            deadline = time.monotonic() + 20
            while isValid(dialog) and dialog.isVisible() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if isValid(dialog) and dialog.isVisible():
                raise RuntimeError('remote_contact_creation_failed')
            deadline = time.monotonic() + 10
            while len(window.state.get('pending', [])) != 1 and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if len(window.state.get('pending', [])) != 1:
                raise RuntimeError('remote_pending_count_failed')
            report['checks'].append('remote_contact_created')
            window._add_contact()
            dialog = window._remote_contact_dialog
            dialog.link.setText(remote_link)
            dialog.add.click()
            deadline = time.monotonic() + 20
            while dialog._busy and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if (dialog._busy or not dialog.isVisible() or dialog.link.text() != remote_link
                    or dialog.message.text() != MESSAGES['remote_already_pending']):
                raise RuntimeError('remote_contact_feedback_failed')
            dialog.reject()
            app.processEvents()
            report['checks'].append('remote_pending_feedback')
            window.lan.toggle()
            if not window.apply.isEnabled():
                raise RuntimeError('pending_apply_failed')
            report['checks'].append('pending_settings')
            window._force_close = True
            window.close()
            deadline = time.monotonic() + 45
            while not window._allow_close and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if not window._allow_close:
                raise RuntimeError('native_shutdown_failed')
            window.worker.thread.join(10)
            if window.worker.thread.is_alive():
                raise RuntimeError('worker_shutdown_failed')
            report['checks'].append('native_tree_stopped')
            profile.wipe()
            if profile.directory.exists():
                raise RuntimeError('scoped_wipe_failed')
            report['checks'].append('scoped_wipe')
            report['success'] = True
        except Exception as error:
            report['error'] = type(error).__name__
            if window is not None and not window._closing:
                window._force_close = True
                window.close()
                deadline = time.monotonic() + 45
                while not window._allow_close and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.02)
    destination.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return 0 if report['success'] else 1
