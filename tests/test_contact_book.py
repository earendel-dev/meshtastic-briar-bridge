"""Check explicit contact identity, literal details, date uncertainty and refresh/delete boundaries."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import unittest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from gui.contact_book import ContactBook


class ContactBookTests(unittest.TestCase):
    """Run the actual Qt page without native sockets, cameras, radio traffic or profile changes."""
    @classmethod
    def setUpClass(cls):
        """Reuse one offscreen Qt application."""
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        """Create duplicate names with distinct identities and real/unknown dates."""
        self.book = ContactBook(lambda text: text)
        self.rows = [dict(key='first', name='<b>same</b>', added_at=None, address=None),
                     dict(key='second', name='<b>same</b>', added_at=1700000000,
                          address='AA:BB:CC:DD:EE:FF', verified=True)]
        self.book.set_rows(self.rows)

    def tearDown(self):
        """Dispose widgets after queued signal handling."""
        self.book.deleteLater()
        self.app.processEvents()

    def select(self, key):
        """Select by immutable identity rather than duplicate display names."""
        for index in range(self.book.list.count()):
            if self.book.list.item(index).data(Qt.ItemDataRole.UserRole) == key:
                self.book.list.setCurrentRow(index)
                return
        self.fail('Missing identity')

    def test_selection_filter_and_refresh_keep_identity(self):
        """A filtered or removed contact cannot turn into an implicitly selected delete target."""
        self.assertIsNone(self.book.selected())
        self.select('second')
        self.book.set_rows(list(reversed(self.rows)))
        self.assertEqual(self.book.selected()['key'], 'second')
        self.book.search.setText('first')
        self.assertIsNone(self.book.selected())
        self.assertFalse(self.book.delete.isEnabled())
        self.book.search.clear()
        self.select('second')
        self.book.set_rows(self.rows[:1])
        self.assertIsNone(self.book.selected())
        self.assertFalse(self.book.delete.isEnabled())

    def test_literal_fields_unknown_date_and_pending_delete(self):
        """Details cannot invent a date/model or interpret a participant's HTML-like name."""
        self.select('first')
        text = self.book.details.toPlainText()
        self.assertIn('<b>same</b>', text)
        self.assertIn('Added: Unknown / not provided', text)
        self.assertIn('Device: Unknown / not provided', text)
        self.select('second')
        emitted = []
        self.book.deleteRequested.connect(emitted.append)
        self.book.delete.click()
        self.assertEqual(emitted[0]['key'], 'second')
        self.book.set_pending(True)
        self.book.delete.click()
        self.assertEqual(len(emitted), 1)
        self.assertIn('2023-', self.book.details.toPlainText())

    def test_notes_keep_separate_drafts_and_byte_limit(self):
        """Polling and equal nicknames cannot move a note to another contact or discard failed edits."""
        self.select('first')
        self.book.notes.setPlainText('Private <b>literal</b> note')
        self.book.set_rows(self.rows)
        self.assertEqual(self.book.notes.toPlainText(), 'Private <b>literal</b> note')
        self.select('second')
        self.book.notes.setPlainText('Second note')
        self.select('first')
        self.assertEqual(self.book.notes.toPlainText(), 'Private <b>literal</b> note')
        emitted = []
        self.book.saveNoteRequested.connect(lambda row, text: emitted.append((row['key'], text)))
        self.book.save_note.click()
        self.assertEqual(emitted, [('first', 'Private <b>literal</b> note')])
        self.book.note_saved('first', emitted[0][1])
        self.assertFalse(self.book.save_note.isEnabled())
        self.select('second')
        self.assertEqual(self.book.notes.toPlainText(), 'Second note')
        self.book.notes.setPlainText('\u042f' * 2049)
        self.assertFalse(self.book.save_note.isEnabled())
