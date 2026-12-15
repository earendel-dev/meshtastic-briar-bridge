"""Exchange native Briar nearby QR payloads in memory through one owned setup dialog."""
import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFileDialog
import zxingcpp

from gui.qr import payload_qr
from remote_contacts import contact_author, DUPLICATE_WARNING, CONTACT_NOTE


def decode_qr(image):
    """Decode only a QR's raw bytes; text conversion would corrupt binary Briar payloads."""
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    result = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode)
    if result is None or not 1 <= len(result.bytes) <= 4096:
        return None
    return base64.b64encode(result.bytes).decode('ascii')


class NearbyDialog(QDialog):
    """Keep camera, decoding, polling and cancellation scoped to one native QR session."""

    def __init__(self, window):
        """Start a separate native setup task without changing the account or forwarding route."""
        super().__init__(window)
        self.window = window
        self.tr = getattr(getattr(window,'localizer',None),'text',lambda text:text)
        self.duplicate_author = ''
        self.session = None
        self.closed = False
        self.scanned = False
        self.polling = False
        self.decoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix='briar-qr')
        self.future = None
        self.last_frame = 0
        self.camera = None
        self.capture = None
        self.last_payload = None
        self.scan_error = ''
        self.setWindowTitle('Add nearby Briar contact')
        self.setMinimumWidth(450)
        layout = QVBoxLayout(self)
        note = QLabel('On the phone choose Add contact nearby. Both devices must scan each other. Enable Wi-Fi/LAN or Bluetooth in Settings.')
        note.setWordWrap(True)
        layout.addWidget(note)
        recovery_note = QLabel(self.tr(CONTACT_NOTE))
        recovery_note.setWordWrap(True)
        recovery_note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(recovery_note)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.qr)
        self.state = QLabel('Starting nearby contact setup')
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.state)
        self.video = QVideoWidget(self)
        self.video.setFixedSize(360, 220)
        self.video.hide()
        self.video.videoSink().videoFrameChanged.connect(self._frame)
        layout.addWidget(self.video)
        self.recover = QPushButton(self.tr('Remove and Add Again'))
        self.recover.hide()
        self.recover.clicked.connect(self._recover)
        layout.addWidget(self.recover)
        row = QHBoxLayout()
        self.camera_button = QPushButton('Scan with camera')
        self.image_button = QPushButton('Open QR image')
        self.camera_button.clicked.connect(self._camera)
        self.image_button.clicked.connect(self._image)
        row.addWidget(self.camera_button)
        row.addWidget(self.image_button)
        layout.addLayout(row)
        close = QPushButton('Close')
        close.clicked.connect(self.reject)
        layout.addWidget(close)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.finished.connect(self._close)
        window.call('request', 'POST', 'bridge/nearby/start', {}, done=self._started)

    def _started(self, result, error):
        """Dispose a start that finishes after dialog closure rather than orphaning its listener."""
        if error or not result:
            if not self.closed:
                self.state.setText('Nearby setup unavailable')
            return
        if self.closed:
            self.window.call('request', 'POST', 'bridge/nearby/stop', dict(session=result['session']))
            return
        self.session = result['session']
        self._result(result, '')

    def _result(self, result, error):
        """Apply only the current setup result and never regenerate a QR during a handshake."""
        self.polling = False
        if self.closed:
            return
        if error:
            self.state.setText('Nearby setup request failed')
            return
        if result.get('session') != self.session:
            return
        states = dict(listening='Waiting for both QR scans', connecting='Connecting to the nearby contact',
            connected='Contact added', failed='Nearby contact setup failed', aborted='Nearby contact setup cancelled')
        self.state.setText(self.tr(self.scan_error or states.get(result['state'], 'Starting nearby contact setup')))
        if result['state'] == 'contact_exists':
            self.duplicate_author = contact_author(result.get('contactAuthor'))
            self.state.setText(self.tr(DUPLICATE_WARNING))
            self.recover.setVisible(bool(self.duplicate_author))
            self.qr.clear()
        payload = result.get('payload')
        if payload and payload != self.last_payload:
            try:
                raw = base64.b64decode(payload, validate=True)
                self.qr.setPixmap(payload_qr(raw))
                self.last_payload = payload
            except (ValueError, TypeError):
                self.state.setText('Invalid native QR payload')
        if result['state'] in ('connected', 'failed', 'aborted', 'contact_exists'):
            self.camera_button.setEnabled(False)
            self.image_button.setEnabled(False)
            if self.camera:
                self.camera.stop()
        if result['state'] == 'connected':
            self.qr.clear()

    def _recover(self):
        """Restart QR setup only after confirmed deletion of the native-proven duplicate."""
        if self.closed or not self.duplicate_author:
            return
        self.recover.setEnabled(False)

        def removed(success, error):
            """Retain cancellation/errors and require a fresh mutual scan after successful removal."""
            if self.closed:
                return
            self.recover.setEnabled(True)
            if not success:
                if error != 'cancelled':
                    self.state.setText(self.tr('Unable to remove the existing contact. Nothing was added.'))
                return
            self.duplicate_author = ''
            self.recover.hide()
            self.session = None
            self.scanned = False
            self.last_payload = None
            self.scan_error = ''
            self.camera_button.setEnabled(True)
            self.image_button.setEnabled(True)
            self.state.setText(self.tr('Starting nearby contact setup'))
            self.window.call('request', 'POST', 'bridge/nearby/start', {}, done=self._started)

        self.window.replace_existing_contact(self.duplicate_author, removed, self)

    def _tick(self):
        """Poll bounded native progress and marshal one decoder result back onto the GUI thread."""
        if self.closed:
            return
        if self.future is not None and self.future.done():
            future, self.future = self.future, None
            try:
                encoded = future.result()
            except Exception:
                self.scan_error = 'QR image could not be decoded'
                self.state.setText(self.scan_error)
            else:
                if encoded and self.session and not self.scanned:
                    self.scan_error = ''
                    self.scanned = True
                    self.window.call('request', 'POST', 'bridge/nearby/scan',
                        dict(session=self.session, payload=encoded), done=self._scanned)
        if self.session and not self.polling:
            self.polling = True
            self.window.call('request', 'GET', 'bridge/nearby', done=self._result)

    def _scanned(self, result, error):
        """Permit another scan after rejection without replacing the local setup identity."""
        if self.closed:
            return
        if error:
            self.scanned = False
            self.scan_error = 'Not a valid nearby Briar QR. Scan the phone nearby-contact screen.'
            self.state.setText(self.scan_error)
        else:
            self.scan_error = ''
            self._result(result, '')

    def _image(self):
        """Decode a deliberately selected image with bounded allocation and no generated files."""
        if self.future is not None or self.scanned:
            return
        path, _ = QFileDialog.getOpenFileName(self, 'Open phone QR image', '', 'Images (*.png *.jpg *.jpeg *.bmp *.webp)')
        if not path:
            return
        try:
            size_bytes = Path(path).stat().st_size
        except OSError:
            self.state.setText('QR image unavailable')
            return
        if size_bytes > 20_000_000:
            self.state.setText('QR image too large')
            return
        reader = QImageReader(path)
        reader.setAllocationLimit(64)
        size = reader.size()
        if size.isEmpty() or size.width() * size.height() > 16_000_000:
            self.state.setText('Invalid or oversized QR image')
            return
        image = reader.read()
        if not image.isNull():
            self.future = self.decoder.submit(decode_qr, image)

    def _camera(self):
        """Access the camera only after an explicit click, keeping all frames in memory."""
        if self.camera is not None:
            self.camera.stop()
            self.camera.deleteLater()
            self.camera = None
            if self.capture:
                self.capture.setCamera(None)
                self.capture.deleteLater()
                self.capture = None
            self.video.hide()
            return
        device = QMediaDevices.defaultVideoInput()
        if device.isNull():
            self.state.setText('Camera unavailable')
            return
        self.camera = QCamera(device, self)
        self.capture = QMediaCaptureSession(self)
        self.capture.setCamera(self.camera)
        self.capture.setVideoOutput(self.video)
        self.video.show()
        self.camera.start()

    def _frame(self, frame):
        """Keep one decoder job at most and limit camera sampling to two frames per second."""
        if self.closed or self.scanned or self.future is not None or time.monotonic() - self.last_frame < .5:
            return
        self.last_frame = time.monotonic()
        image = frame.toImage()
        if not image.isNull():
            image = image.scaled(1280, 1280, Qt.AspectRatioMode.KeepAspectRatio)
            self.future = self.decoder.submit(decode_qr, image)

    def _close(self, _result):
        """Stop camera and native setup once, while allowing already verified contacts to persist."""
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        if self.camera:
            self.camera.stop()
        if self.session:
            self.window.call('request', 'POST', 'bridge/nearby/stop', dict(session=self.session))
        self.decoder.shutdown(wait=False, cancel_futures=True)
