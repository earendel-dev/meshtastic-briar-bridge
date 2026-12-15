"""Expose manual Bluetooth recovery without blocking the bridge controls."""
import asyncio
import sys
import threading

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from bluetooth_recovery import restart_bluetooth


_restart_lock = threading.Lock()


class BluetoothRecovery(QWidget):
    """Offer a confirmed WinRT restart and a direct Windows Settings fallback."""
    finished = Signal(bool)
    recovered = Signal()

    def __init__(self, translate, parent=None):
        """Place recovery beside the existing Bluetooth transport and diagnostics."""
        super().__init__(parent)
        self.translate = translate
        layout = QVBoxLayout(self)
        self.restart = QPushButton(translate('Restart Bluetooth'))
        self.restart.clicked.connect(self._restart)
        layout.addWidget(self.restart)
        self.settings = QPushButton(translate('Open Windows Bluetooth settings'))
        self.settings.clicked.connect(self._settings)
        layout.addWidget(self.settings)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setProperty('translationDisabled', True)
        layout.addWidget(self.status)
        self.finished.connect(self._complete)
        self.setVisible(sys.platform == 'win32')

    def _settings(self):
        """Open the Windows Bluetooth page without changing device settings."""
        QDesktopServices.openUrl(QUrl('ms-settings:bluetooth'))

    def _restart(self):
        """Confirm the system-wide effect before scheduling one bounded restart."""
        tr = self.translate
        if _restart_lock.locked():
            return
        if QMessageBox.question(self, tr('Restart Bluetooth'),
                tr('Restart Windows Bluetooth now? Other Bluetooth devices may disconnect.'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        if not _restart_lock.acquire(blocking=False):
            return
        self.restart.setEnabled(False)
        self.status.setText(tr('Restarting Windows Bluetooth…'))

        def run():
            """Allow the explicit user operation to restore power before the process exits."""
            success = False
            try:
                from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
                init_apartment(ApartmentType.MULTI_THREADED)
                try:
                    success = asyncio.run(restart_bluetooth())
                finally:
                    uninit_apartment()
            except (ImportError, OSError, RuntimeError, TimeoutError):
                pass
            finally:
                _restart_lock.release()
                try:
                    self.finished.emit(success)
                except RuntimeError:
                    pass

        try:
            threading.Thread(target=run, name='bluetooth-recovery', daemon=False).start()
        except RuntimeError:
            _restart_lock.release()
            self._complete(False)

    def _complete(self, success):
        """Restore the controls and present the next action when Windows denies control."""
        self.restart.setEnabled(True)
        text = ('Bluetooth is on. You can search for devices again.' if success else
                'Bluetooth could not be restarted. Open Windows Bluetooth settings to check the adapter.')
        self.status.setText(self.translate(text))
        if success:
            self.recovered.emit()
