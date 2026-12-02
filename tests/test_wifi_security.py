"""Check the local radio confidentiality notice with the actual Qt widget."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from wifi_security import WIFI_WARNING, wifi_warning
from radio_chat_text import TEXT


class WifiWarningTests(unittest.TestCase):
    """Keep the warning literal, wrapping and available in every supported locale."""

    def test_notice_and_translations(self):
        """Render the warning using English and all three translated strings."""
        app = QApplication.instance() or QApplication([])
        for text in (WIFI_WARNING, *TEXT[WIFI_WARNING]):
            label = wifi_warning(lambda source: text)
            self.assertEqual(label.text(), text)
            self.assertTrue(label.wordWrap())
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
            label.deleteLater()
        app.processEvents()
