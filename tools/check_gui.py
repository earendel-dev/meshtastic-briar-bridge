"""Exercise real offscreen Qt startup and orderly native-client shutdown."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QFont
from app_profile import AppProfile
from gui.window import MainWindow


def main():
    """Verify widget construction, pending Apply state and a real backend lifecycle."""
    app = QApplication([])
    QFontDatabase.addApplicationFont('C:/Windows/Fonts/consola.ttf')
    app.setFont(QFont('Consolas', 10))
    profile = AppProfile(ROOT / 'work' / ('gui check ' + secrets.token_hex(5)))
    profile.load()
    profile.values['lan'] = False
    profile.save()
    window = MainWindow(ROOT, profile)
    window.show()
    deadline = time.monotonic() + 130
    while not window._ready and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.02)
    try:
        assert window._ready, 'Native client did not start'
        assert window.tabs.count() == 9
        assert not window.apply.isEnabled()
        window.lan.setChecked(not window.lan.isChecked())
        assert window.apply.isEnabled()
        window.lan.setChecked(not window.lan.isChecked())
        assert not window.apply.isEnabled()
        for _ in range(10):
            for index in range(window.tabs.count()):
                window.tabs.setCurrentIndex(index)
                app.processEvents()
        body = '🛰 test'
        window.private.compose.setPlainText(body)
        nickname = profile.values['nickname']
        prefix = len(f'{nickname}: '.encode('utf-8'))
        limit = window.private.limit
        used = len(body.encode('utf-8'))
        assert window.public_controls.show_nickname.isChecked()
        assert f'{used}/{limit - prefix}' in window.private.count.text()
        window.public_controls.show_nickname.setChecked(False)
        assert f'{used}/{limit}' in window.private.count.text()
        window.tabs.setCurrentIndex(0)
        app.processEvents()
        window.grab().save(str(ROOT / 'work/gui-bridge.png'))
        print('Qt startup, native readiness, tabs, pending settings and Unicode composer passed', flush=True)
    finally:
        window.close()
        deadline = time.monotonic() + 40
        while not window._allow_close and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.02)
        assert window._allow_close, 'Native GUI shutdown did not drain'
        window.worker.thread.join(10)
        assert not window.worker.thread.is_alive()


if __name__ == '__main__':
    main()
