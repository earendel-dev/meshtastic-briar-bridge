"""Own bounded network checks and the verified-metadata manual update flow."""
from datetime import datetime
import threading
import time

from PySide6.QtCore import QObject, QSettings, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QGroupBox, QLabel, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

from app_updates import compatible_release, display_version, verify_download


class AppUpdates(QObject):
    changed = Signal()
    verification_finished = Signal(object, bool)
    MAX_RESPONSE = 1024 * 1024
    CACHE_SECONDS = 60

    def __init__(self, window, app_name, version, translate, journal, notify, settings=None, *, network_route=lambda: False):
        """Bind one update checker and its timers to the window lifetime."""
        super().__init__(window)
        self.window, self.app_name, self.version = window, app_name, version
        self.translate, self.journal, self.notify = translate, journal, notify
        self._settings = settings if settings is not None else QSettings('earendel-dev', app_name)
        self.automatic_checks = self._settings.value('updates/automatic_check', False, type=bool)
        self.network_route = network_route
        self._last_route = False
        self.url = QUrl(f'https://api.github.com/repos/earendel-dev/{app_name}/releases?per_page=30')
        self.release = self.checked = self._reply = None
        self.status = 'Updates have not been checked'
        self.closing = self.exit_ready = self._system_exit = False
        self._etag = b''
        self._cache_at = float('-inf')
        self._cache = None
        self.verifying = False
        self.verification = ''
        self.verification_finished.connect(self._show_verification)
        self._notified = None
        self._net = QNetworkAccessManager(self)
        self._close_delay = QTimer(self, singleShot=True, interval=5000)
        self._close_delay.timeout.connect(self._begin_close_check)
        self._deadline = QTimer(self, singleShot=True, interval=5000)
        self._deadline.timeout.connect(self._abort_reply)
        QApplication.instance().commitDataRequest.connect(self.bypass_close_check)

    @property
    def update_available(self):
        """Distinguish a newer release from metadata for the installed version."""
        return self.release is not None and self.release.tag.removeprefix('v') != self.version.removeprefix('v')

    def set_automatic_checks(self, enabled):
        """Persist the automatic check preference without disabling manual checks."""
        self.automatic_checks = bool(enabled)
        self._settings.setValue('updates/automatic_check', self.automatic_checks)
        self._settings.sync()
        self.changed.emit()

    def defer_close(self):
        """Delay the first ordinary exit before reusing or requesting release metadata."""
        if not self.automatic_checks or self.exit_ready or self._system_exit or QApplication.instance().isSavingSession():
            return False
        if self.network_route() is False:
            return False
        if not self.closing:
            self.closing = True
            self._close_delay.start()
        return True

    def bypass_close_check(self, *_):
        """Cancel network and prompt work during a terminal or operating system exit."""
        self._system_exit = True
        self._close_delay.stop()
        self._abort_reply()

    def _begin_close_check(self):
        """Reuse a recent successful check before requesting GitHub again."""
        if (self._reply is None and self.network_route() == self._last_route
                and self._last_route is not False and time.monotonic() - self._cache_at < self.CACHE_SECONDS):
            self._finish_close()
        else:
            self.check()

    def _abort_reply(self):
        """Cancel an outstanding request when its absolute deadline expires."""
        if self._reply is not None:
            self._reply.abort()

    def check(self):
        """Send one HTTPS request with an optional conditional validation header."""
        if self._system_exit or self._reply is not None:
            return
        route = self.network_route()
        if route is False:
            self.release = None
            self.status = 'Application updates need an allowed network connection'
            self.changed.emit()
            if self.closing:
                self._finish_close()
            return
        if route != self._last_route:
            self._net.clearAccessCache()
            self._etag = b''
            self._cache = None
            self._cache_at = float('-inf')
        self._last_route = route
        if route is None:
            proxy = QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
        else:
            host, port = route
            proxy = QNetworkProxy(QNetworkProxy.ProxyType.Socks5Proxy, host, port)
        self._net.setProxy(proxy)
        request = QNetworkRequest(self.url)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setRawHeader(b'Accept', b'application/vnd.github+json')
        request.setRawHeader(b'User-Agent', self.app_name.encode('ascii'))
        if self._etag:
            request.setRawHeader(b'If-None-Match', self._etag)
        self.status = 'Checking for updates'
        self.release = None
        self.verification = ''
        self._body = bytearray()
        reply = self._reply = self._net.get(request)
        reply.setReadBufferSize(65536)
        reply.readyRead.connect(self._read)
        reply.finished.connect(self._finished)
        self._deadline.start()
        self.changed.emit()

    def _read(self):
        """Buffer a bounded release listing without blocking the Qt event loop."""
        if self._reply is not None:
            self._body.extend(bytes(self._reply.readAll()))
            if len(self._body) > self.MAX_RESPONSE:
                self._reply.abort()

    def _finished(self):
        """Validate the reply and publish the session cache or a fixed failure state."""
        reply, self._reply = self._reply, None
        self._deadline.stop()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        valid = (reply.error() == QNetworkReply.NetworkError.NoError
                 and self.network_route() == self._last_route)
        self._body.extend(bytes(reply.readAll()))
        try:
            if status == 304 and self._etag and valid:
                self.release = self._cache
            elif status == 200 and valid and len(self._body) <= self.MAX_RESPONSE:
                self.release = compatible_release(self._body, self.version, self.app_name,
                                                  include_current=True)
                etag = bytes(reply.rawHeader('ETag'))
                self._etag = etag if len(etag) <= 256 and b'\r' not in etag and b'\n' not in etag else b''
                self._cache = self.release
            else:
                raise ValueError('Release check failed')
        except (ValueError, RecursionError):
            self.status = 'Unable to check GitHub Releases'
            if not self._system_exit:
                self.journal('updates_check_failed')
        else:
            self.checked = datetime.now().astimezone()
            self._cache_at = time.monotonic()
            available = self.update_available
            self.status = 'Update available' if available else 'No compatible update available'
            self.journal('updates_available' if available else 'updates_checked')
            if available and not self.closing and self._notified != self.release.tag:
                self._notified = self.release.tag
                self.notify('notify_updates')
        finally:
            reply.deleteLater()
            self._body.clear()
        self.changed.emit()
        if self.closing and not self._close_delay.isActive() and not self._system_exit:
            self._finish_close()

    def _finish_close(self):
        """Offer an available manual update before resuming normal shutdown."""
        if self.update_available:
            self.offer()
        if not self._system_exit:
            self.exit_ready = True
            self.window.close()

    def open_releases(self):
        """Open the repository in the user's browser after an explicit click."""
        QDesktopServices.openUrl(QUrl(f'https://github.com/earendel-dev/{self.app_name}/releases'))

    def offer(self):
        """Ask before opening the validated release page in the default browser."""
        release = self.release
        if not self.update_available or self._system_exit:
            return
        tr = self.translate
        answer = QMessageBox.question(self.window, tr('Update available'),
            tr('Open GitHub for a manual update? Verify the SHA-256 before launching the new file.')
            + f'\n\n{display_version(release.tag)}\nSHA-256: {release.checksum}',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes and not self._system_exit:
            QDesktopServices.openUrl(QUrl(f'https://github.com/earendel-dev/{self.app_name}/releases/tag/{release.tag}'))


    def verify_file(self):
        """Choose a downloaded executable and verify its digest in a background thread."""
        release = self.release
        if release is None or self.verifying or self.closing:
            return
        path, _ = QFileDialog.getOpenFileName(self.window, self.translate('Verify downloaded file'),
                                             '', 'Windows executable (*.exe)')
        if not path:
            return
        self.verifying = True
        self.verification = 'Verifying SHA-256'
        self.changed.emit()
        threading.Thread(target=self._verify, args=(path, release), daemon=True,
                         name='Update verification').start()

    def _verify(self, path, release):
        """Hash the selected file and signal the result back to Qt."""
        try:
            valid = verify_download(path, release)
        except OSError:
            valid = False
        try:
            self.verification_finished.emit(release, valid)
        except RuntimeError:
            pass

    def _show_verification(self, release, valid):
        """Display the digest result for the same release metadata that was verified."""
        self.verifying = False
        if self.release == release:
            self.verification = 'SHA-256 matches' if valid else 'Unable to verify SHA-256'
        self.journal('updates_verified' if valid else 'updates_verification_failed')
        self.changed.emit()


class UpdatesPanel(QGroupBox):
    def __init__(self, updates, translate):
        """Bind update controls to the window-owned checker."""
        super().__init__(translate('Application updates'))
        self.updates, self.translate = updates, translate
        layout = QVBoxLayout(self)
        self.installed = QLabel(display_version(updates.version))
        self.automatic = QCheckBox(translate('Automatically check for application updates'))
        self.automatic.setChecked(updates.automatic_checks)
        self.automatic.toggled.connect(updates.set_automatic_checks)
        layout.addWidget(self.automatic)
        self.state = QLabel()
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        self.state.setWordWrap(True)
        self.state.setProperty('translationDisabled', True)
        self.notes = QPlainTextEdit(readOnly=True)
        self.notes.setMaximumHeight(130)
        self.check = QPushButton(translate('Check for updates'))
        self.check.clicked.connect(updates.check)
        self.manual = QPushButton(translate('Open GitHub Releases in browser'))
        self.manual.clicked.connect(updates.open_releases)
        self.verify = QPushButton(translate('Verify downloaded file'))
        self.verify.clicked.connect(updates.verify_file)
        layout.addWidget(QLabel(translate('Installed version')))
        layout.addWidget(self.installed)
        for widget in (self.state, self.notes, self.check, self.manual, self.verify):
            layout.addWidget(widget)
        updates.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        """Render only current release metadata and available update actions."""
        tr, updates = self.translate, self.updates
        release = updates.release
        lines = [tr(updates.status)]
        if updates.checked:
            lines.append(tr('Last checked') + ' ' + updates.checked.isoformat(timespec='seconds'))
        if release:
            lines.extend((tr('Available version') + ' ' + display_version(release.tag), 'SHA-256 ' + release.checksum))
        if updates.verification:
            lines.append(tr(updates.verification))
        self.state.setText('\n'.join(lines))
        self.notes.setPlainText(release.notes if release else '')
        self.notes.setVisible(bool(release and release.notes))
        self.check.setEnabled(updates._reply is None and not updates.closing)
        self.verify.setEnabled(release is not None and not updates.verifying and not updates.closing)
