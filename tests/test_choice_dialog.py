"""Verify identity-bound invitation choice and real popup interaction without native contact actions."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import unittest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox
from gui.choice_dialog import ChoiceDialog


class ChoiceDialogTests(unittest.TestCase):
    """Keep same-name contacts distinct and prevent hidden/implicit selections."""

    @classmethod
    def setUpClass(cls):
        """Own a Qt loop for the actual recipient dialog."""
        cls.app = QApplication.instance() or QApplication([])

    def test_search_and_field_click_require_an_explicit_visible_identity(self):
        """A full ID can distinguish equal names and search cannot silently accept a contact."""
        dialog = ChoiceDialog(None, 'Invite contact', [('Same name', dict(id='author-A')), ('Same name', dict(id='author-B'))])
        try:
            dialog.show()
            self.app.processEvents()
            self.assertIsNone(dialog.selected())
            dialog.search.setText('author-B')
            self.assertTrue(dialog.choices.view().isRowHidden(0))
            self.assertFalse(dialog.choices.view().isRowHidden(1))
            self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
            QTest.mouseClick(dialog.choices, Qt.MouseButton.LeftButton, pos=dialog.choices.rect().center())
            self.app.processEvents()
            self.assertTrue(dialog.choices.view().isVisible())
            dialog.choices.hidePopup()
            dialog.choices.setCurrentIndex(1)
            self.assertEqual(dialog.selected(), dict(id='author-B'))
            dialog.search.setText('author-A')
            self.assertIsNone(dialog.selected())
            self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
        finally:
            dialog.close()
            dialog.deleteLater()
            self.app.processEvents()
