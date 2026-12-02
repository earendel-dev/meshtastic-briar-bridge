"""Verify binary QR interoperability and dialog lifecycle without accessing a camera or network."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import base64
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtGui import QImage

from gui.nearby import NearbyDialog, decode_qr
from gui.qr import payload_qr
from gui.language import Localizer


class WindowFixture(QWidget):
    """Record authenticated native requests without starting any actual protocol client."""

    def __init__(self):
        """Expose the parent command boundary used by the real nearby dialog."""
        super().__init__()
        self.requests = []

    def call(self, *args, done=None):
        """Retain callbacks so tests can deliver intentionally late native responses."""
        self.requests.append((args, done))


class NearbyQrTests(unittest.TestCase):
    """Protect raw-byte QR encoding and per-session cancellation semantics."""

    @classmethod
    def setUpClass(cls):
        """Reuse the test process Qt application for in-memory raster decoding."""
        cls.app = QApplication.instance() or QApplication([])

    def test_qr_roundtrip_preserves_all_byte_values(self):
        """A Latin-1/text conversion must not corrupt NUL or non-ASCII BQP bytes."""
        raw = bytes(range(256))
        result = decode_qr(payload_qr(raw, 600).toImage())
        self.assertEqual(base64.b64decode(result), raw)

    def test_camera_and_premultiplied_formats_decode(self):
        """Qt camera frames may use formats the decoder cannot accept without conversion."""
        raw = bytes(range(96))
        image = payload_qr(raw, 600).toImage()
        for format in (QImage.Format.Format_ARGB32_Premultiplied, QImage.Format.Format_RGBX8888,
                       QImage.Format.Format_RGBA8888, QImage.Format.Format_Grayscale8):
            with self.subTest(format=format):
                result = decode_qr(image.convertToFormat(format))
                self.assertEqual(base64.b64decode(result), raw)

    def test_close_before_start_response_stops_only_that_late_session(self):
        """A delayed start after closing its dialog cannot leave a native listener orphaned."""
        window = WindowFixture()
        with patch('gui.nearby.QCamera') as camera:
            dialog = NearbyDialog(window)
            callback = window.requests[0][1]
            dialog.reject()
            callback(dict(session='closed-session', payload='', state='listening'), '')
            self.assertEqual(window.requests[-1][0],
                ('request', 'POST', 'bridge/nearby/stop', dict(session='closed-session')))
            camera.assert_not_called()
        dialog.deleteLater()
        window.deleteLater()

    def test_foreign_result_does_not_replace_current_session(self):
        """Late polling state must not change this dialog's QR or session identity."""
        window = WindowFixture()
        dialog = NearbyDialog(window)
        dialog._started(dict(session='current', payload='', state='listening'), '')
        before = dialog.state.text()
        dialog._result(dict(session='obsolete', payload='', state='connected'), '')
        self.assertEqual(dialog.state.text(), before)
        self.assertEqual(dialog.session, 'current')
        dialog.reject()
        dialog.deleteLater()
        window.deleteLater()

    def test_status_refresh_and_language_changes_cannot_clear_qr_image(self):
        """A QR label contains a pixmap, so translating its empty text must never replace it."""
        window = WindowFixture()
        localizer = Localizer(window, 'en')
        dialog = NearbyDialog(window)
        raw = bytes(range(64))
        dialog._started(dict(session='current', payload=base64.b64encode(raw).decode(), state='listening'), '')
        for code in ('ru', 'zh', 'fa', 'en'):
            localizer.set_language(code)
            localizer.apply(dialog)
            self.assertIsNotNone(dialog.qr.pixmap())
            self.assertFalse(dialog.qr.pixmap().isNull())
            self.assertEqual(base64.b64decode(decode_qr(dialog.qr.pixmap().toImage())), raw)
        dialog.reject()
        dialog.deleteLater()
        window.deleteLater()


if __name__ == '__main__':
    unittest.main()
