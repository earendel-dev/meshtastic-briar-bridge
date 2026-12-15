"""Exercise offline contact controls and Bluetooth recovery without changing device power."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PySide6.QtWidgets import QApplication, QMessageBox

from contact_retention import older_contact
from bluetooth_recovery import restart_bluetooth
from gui.contact_book import ContactBook


class ContactRetentionTests(unittest.TestCase):
    def test_age_controls_preview_the_whole_book_and_require_confirmation(self):
        """Select older saved contacts only, including an offline filtered-out row."""
        app = QApplication.instance() or QApplication([])
        now = time()
        book = ContactBook(str)
        self.addCleanup(book.deleteLater)
        book.set_rows([dict(key='old', name='Old peer', added_at=now - 10 * 86400, connected=False),
                       dict(key='new', name='Recent peer', added_at=now - 10),
                       dict(key='legacy', name='Unknown date', added_at=None),
                       dict(key='seen', name='Observed', saved=False, added_at=now - 12 * 86400)])
        book.search.setText('Recent peer')
        selected = []
        book.bulkDeleteRequested.connect(lambda rows, cutoff: selected.append((rows, cutoff)))
        self.assertEqual((book.days.minimum(), book.days.maximum()), (1, 30))
        self.assertFalse(book.delete_older.isEnabled())
        book.by_age.setChecked(True)
        book.days.setValue(5)
        self.assertIn('1 eligible', book.age_summary.text())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel):
            book.delete_older.click()
        self.assertEqual(selected, [])
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            book.delete_older.click()
        self.assertEqual([row['key'] for row in selected[0][0]], ['old'])
        self.assertFalse(older_contact(selected[0][1], selected[0][1]))
        self.assertFalse(older_contact(None, selected[0][1]))
        app.processEvents()


class BluetoothRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_denied_access_does_not_toggle_the_adapter(self):
        """Treat Windows permission denial as a manual settings fallback."""
        from winrt.windows.devices.radios import RadioAccessStatus, RadioKind, RadioState
        radio = SimpleNamespace(kind=RadioKind.BLUETOOTH, state=RadioState.ON, set_state_async=AsyncMock())
        winrt = SimpleNamespace(get_radios_async=AsyncMock(return_value=[radio]),
                                request_access_async=AsyncMock(return_value=RadioAccessStatus.DENIED_BY_SYSTEM))
        with patch('winrt.windows.devices.radios.Radio', winrt):
            self.assertFalse(await restart_bluetooth())
        radio.set_state_async.assert_not_awaited()

    async def test_permitted_restart_observes_off_and_restores_on(self):
        """Verify the actual power transition sequence using an inert Windows adapter."""
        from winrt.windows.devices.radios import RadioAccessStatus, RadioKind, RadioState
        radio = SimpleNamespace(kind=RadioKind.BLUETOOTH, state=RadioState.ON)
        calls = []

        async def change(state):
            """Simulate Windows completing a permitted power change."""
            calls.append(state)
            radio.state = state
            return RadioAccessStatus.ALLOWED

        radio.set_state_async = change
        winrt = SimpleNamespace(get_radios_async=AsyncMock(return_value=[radio]),
                                request_access_async=AsyncMock(return_value=RadioAccessStatus.ALLOWED))
        with patch('winrt.windows.devices.radios.Radio', winrt):
            self.assertTrue(await restart_bluetooth())
        self.assertEqual(calls, [RadioState.OFF, RadioState.ON])


class NativeRemovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_bulk_revalidates_added_dates_and_native_ids(self):
        """Pass only unchanged confirmed old rows to the real single-contact contract."""
        from bridge_engine import BridgeEngine
        current = [dict(key='offline', contactId=4, added_at=100, connected=False),
                   dict(key='replacement', contactId=7, added_at=100, connected=False),
                   dict(key='changed-date', contactId=9, added_at=200, connected=True)]
        selected = [current[0], dict(current[1], contactId=1), dict(current[2], added_at=100)]
        engine = SimpleNamespace(backend=SimpleNamespace(request=AsyncMock(return_value=current)),
                                 delete_contact=AsyncMock(), journal=lambda *args: None)
        self.assertEqual(await BridgeEngine.delete_older_contacts(engine, selected, 250),
                         dict(deleted=['offline'], failed=2))
        engine.delete_contact.assert_awaited_once_with(current[0])
