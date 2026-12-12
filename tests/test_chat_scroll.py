"""Verify actual Qt scroll behavior for refreshed chat snapshots."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import unittest
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QPlainTextEdit
from chat_scroll import update_transcript


class ChatScrollTests(unittest.TestCase):
    """Cover idle refresh, appended messages, reading history and conversation switches."""

    @classmethod
    def setUpClass(cls):
        """Keep one offscreen application for the widget group."""
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        """Create a genuinely scrollable transcript with bounded visible dimensions."""
        self.view = QPlainTextEdit()
        self.view.resize(400, 160)
        self.view.show()
        self.text = '\n'.join('Message ' + str(number) for number in range(200))
        update_transcript(self.view, self.text, 'first')
        self.app.processEvents()

    def tearDown(self):
        """Release the transcript and its native window after each test."""
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()

    def test_initial_and_bottom_append_show_the_latest_message(self):
        """New conversations and a reader already at the bottom follow new messages."""
        bar = self.view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        update_transcript(self.view, self.text + '\nLatest message', 'first')
        self.assertEqual(bar.value(), bar.maximum())

    def test_unchanged_refresh_preserves_scroll_and_selection(self):
        """Polling the same snapshot must not replace the document or reset selection."""
        cursor = self.view.textCursor()
        cursor.setPosition(4)
        cursor.setPosition(10, QTextCursor.MoveMode.KeepAnchor)
        self.view.setTextCursor(cursor)
        self.view.verticalScrollBar().setValue(30)
        update_transcript(self.view, self.text, 'first')
        self.assertEqual(self.view.verticalScrollBar().value(), 30)
        self.assertEqual(self.view.textCursor().selectedText(), cursor.selectedText())

    def test_append_does_not_pull_a_history_reader_to_an_edge(self):
        """New content leaves a deliberate history-reading position unchanged."""
        self.view.verticalScrollBar().setValue(30)
        update_transcript(self.view, self.text + '\nNew message', 'first')
        self.assertEqual(self.view.verticalScrollBar().value(), 30)

    def test_explicit_conversation_change_starts_at_the_bottom(self):
        """A selected new recipient must not inherit another conversation's scroll offset."""
        self.view.verticalScrollBar().setValue(30)
        update_transcript(self.view, self.text, 'second')
        self.assertEqual(self.view.verticalScrollBar().value(), self.view.verticalScrollBar().maximum())
