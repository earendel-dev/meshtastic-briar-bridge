"""Launch the Windows Briar bridge GUI; no interactive command-line client is provided."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys

from PySide6.QtCore import QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox

from app_profile import AppProfile
from gui.window import MainWindow
import quiet_spawn
import secure_config
from app_version import APP_NAME
from startup_indicator import finish_startup


def _lock_profile(directory):
    """Keep exclusive ownership even while Wipe removes the private profile tree."""
    directory = directory.resolve()
    lock_path = directory.with_name(f'.{directory.name}.meshbriar.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(lock_path))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise OSError('Profile lock unavailable')
    return lock


def main(argv=None):
    """Acquire per-user profile ownership before unlocking or starting its native client."""
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--minimized', action='store_true')
    parser.add_argument('--self-check', type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.self_check:
        finish_startup()
        from app_selfcheck import run
        return run(options.self_check)
    quiet_spawn.set_hidden(True)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    QFontDatabase.addApplicationFont('C:/Windows/Fonts/consola.ttf')
    app.setFont(QFont('Segoe UI', 10))
    directory = options.profile or Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'MeshBriarBridge/profile'
    name = 'MeshBriarBridge-' + hashlib.sha256(str(directory.resolve()).casefold().encode()).hexdigest()[:32]
    client = QLocalSocket()
    client.connectToServer(name)
    if client.waitForConnected(200):
        client.disconnectFromServer()
        finish_startup()
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    try:
        lock = _lock_profile(directory)
    except (OSError, ValueError):
        finish_startup()
        QMessageBox.warning(None, 'Profile unavailable', 'This profile is already open or unavailable.')
        return 1
    try:
        if not server.listen(name):
            finish_startup()
            QMessageBox.warning(None, 'Profile unavailable', 'The application activation endpoint is unavailable.')
            return 1
        profile = AppProfile(directory)
        while True:
            try:
                profile.load()
                break
            except secure_config.PasswordRequired:
                finish_startup()
                password, okay = QInputDialog.getText(None, 'Unlock client', 'Password', QLineEdit.EchoMode.Password)
                if not okay:
                    return 0
                try:
                    profile.load(password)
                    break
                except secure_config.PasswordError:
                    QMessageBox.warning(None, 'Unlock failed', 'Incorrect password or damaged profile.')
        root = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
        window = MainWindow(root, profile)

        def activate():
            """Raise the already running profile window for a repeated launch."""
            while server.hasPendingConnections():
                connection = server.nextPendingConnection()
                connection.disconnectFromServer()
                connection.deleteLater()
            window.showNormal()
            window.raise_()
            window.activateWindow()

        server.newConnection.connect(activate)
        window.showMinimized() if options.minimized else window.show()
        finish_startup()
        return app.exec()
    except Exception:
        finish_startup()
        QMessageBox.critical(None, 'Startup failed', 'The protected profile could not be opened. Existing files were preserved.')
        return 1
    finally:
        server.close()
        lock.unlock()


if __name__ == '__main__':
    raise SystemExit(main())
