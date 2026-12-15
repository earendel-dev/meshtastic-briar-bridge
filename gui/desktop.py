"""Own tray visibility, generic notifications and opt-in Windows idle-sleep prevention."""
import ctypes
import os

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

from desktop_integration import on_ac_power
from desktop_notices import NOTICE_TEXT, NoticeThrottle


class DesktopController(QObject):
    """Apply desktop preferences without changing native transport or message policy."""

    def __init__(self, window):
        """Install one tray owner and one GUI-thread power-policy timer."""
        super().__init__(window)
        self.window = window
        self.preferences = {}
        self._awake = False
        self.notices = NoticeThrottle()
        self.tray = QSystemTrayIcon(window.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon), window)
        self.tray.setToolTip('meshtastic-briar-bridge')
        menu = QMenu(window)
        menu.addAction('Open', self.open)
        menu.addAction('Wipe', window._wipe)
        menu.addSeparator()
        menu.addAction('Quit', self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.open() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.timer = QTimer(self)
        self.timer.setInterval(10000)
        self.timer.timeout.connect(self.refresh_power)
        self.timer.start()

    def apply(self, preferences):
        """Apply only committed preferences and expose a reachable tray when close-to-tray is enabled."""
        self.preferences = dict(preferences)
        if QSystemTrayIcon.isSystemTrayAvailable() and (
                self.preferences.get('close_to_tray') or self.preferences.get('notifications')
                or any(self.preferences.get(key) for key in NOTICE_TEXT)):
            self.tray.show()
        else:
            self.tray.hide()
        self.refresh_power()

    def open(self):
        """Restore the running application without creating another protocol instance."""
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def quit(self):
        """Request a full client shutdown instead of applying close-to-tray behavior."""
        self.window._force_close = True
        self.window.close()

    def notify(self):
        """Show no sender or message content in an optional background notification."""
        if self.preferences.get('notifications') and not self.window.isActiveWindow():
            self.tray.showMessage('meshtastic-briar-bridge', 'New private message', QSystemTrayIcon.MessageIcon.Information, 5000)

    def notify_diagnostic(self, key):
        """Show a fixed diagnostic notification after throttling."""
        if self.notices.allow(key, self.preferences, self.tray.isVisible()):
            self.tray.showMessage('meshtastic-briar-bridge', self.window.localizer.text(NOTICE_TEXT[key]))

    def refresh_power(self):
        """Prevent only automatic system sleep while relaying on AC, preserving display and lid policy."""
        state = self.window.state
        relaying = bool(state.get('bridge', {}).get('active') or any(row.get('connected') for row in state.get('contacts', [])))
        desired = bool(self.preferences.get('stay_awake') and relaying and on_ac_power())
        if desired != self._awake and os.name == 'nt':
            result = ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (1 if desired else 0))
            if not result:
                return
        self._awake = desired

    def close(self):
        """Release this GUI thread's power request and remove its tray icon."""
        self.timer.stop()
        self.tray.hide()
        if self._awake and os.name == 'nt':
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        self._awake = False
