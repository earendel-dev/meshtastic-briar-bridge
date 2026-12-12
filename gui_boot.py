"""Launch the Windows Briar bridge GUI; no interactive command-line client is provided."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox

from app_profile import AppProfile
from gui.window import MainWindow
import quiet_spawn
import secure_config
from app_version import APP_NAME


def main(argv=None):
    """Acquire per-user profile ownership before unlocking or starting its native client."""
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--minimized', action='store_true')
    parser.add_argument('--self-check', type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.self_check:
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
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(name):
        QMessageBox.warning(None, 'Profile unavailable', 'This profile is already open.')
        return 1
    try:
        profile = AppProfile(directory)
        while True:
            try:
                profile.load()
                break
            except secure_config.PasswordRequired:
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
        return app.exec()
    except Exception:
        QMessageBox.critical(None, 'Startup failed', 'The protected profile could not be opened. Existing files were preserved.')
        return 1
    finally:
        server.close()


if __name__ == '__main__':
    raise SystemExit(main())
