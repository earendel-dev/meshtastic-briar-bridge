"""Exercise administrator radio controls and asynchronous lifetime boundaries without RF."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import random
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from gui.meshtastic_chat import ChatController, MeshtasticChatPage
from test_meshtastic_admin import InterfaceFixture
import radio_ownership as ownership


class AdministratorChatUiTests(unittest.TestCase):
    """Drive actual widgets while replacing only native connection and discovery adapters."""

    @classmethod
    def setUpClass(cls):
        """Own one offscreen Qt event loop for all radio-card interactions."""
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        """Create one explicit candidate and an inert SDK with two equal-name recipients."""
        self.selection = dict(kind='tcp', target='fixture-admin-ui', label='Fixture')
        self.interface = InterfaceFixture()
        self.factory_patch = patch('meshtastic_admin.open_radio', return_value=self.interface)
        self.factory = self.factory_patch.start()
        self.controller = ChatController(lambda kind, on_found=None: [dict(self.selection)], lambda: dict(self.selection))
        self.page = MeshtasticChatPage(self.controller)
        self.page.resize(960, 700)
        self.page.show()
        self.app.processEvents()

    def wait(self, condition):
        """Pump real queued results until a bounded observable condition is satisfied."""
        deadline = time.monotonic() + 4
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.app.processEvents()
        self.assertTrue(condition())

    def settle(self):
        """Require completion and GUI delivery of the currently owned command."""
        self.wait(lambda: not self.controller.busy)

    def connect(self):
        """Use the shared-radio shortcut without starting or stopping a bridge."""
        self.page.use_bridge.click()
        self.wait(lambda: self.page.state['connected'])
        self.assertNotEqual(self.page.status.text(), '…')

    def tearDown(self):
        """Wait for the background owner before deleting widgets or native fixtures."""
        self.wait(self.controller.shutdown)
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        self.factory_patch.stop()
        self.assertFalse(ownership.active_selections())

    def test_search_is_explicit_and_composer_enforces_actual_utf8_payload_size(self):
        """Discovery does not connect; only an explicit channel and bounded text enable Send."""
        self.page.search_buttons[2].click()
        self.wait(lambda: self.page.devices.count() == 1)
        self.assertEqual(self.factory.call_count, 0)
        self.connect()
        self.assertEqual(self.page.recipient.currentIndex(), -1)
        self.assertFalse(self.page.send.isEnabled())
        self.page.recipient.setCurrentIndex(0)
        self.settle()
        self.page.compose.setPlainText('🙂' * 56)
        self.assertFalse(self.page.send.isEnabled())
        self.page.compose.setPlainText('public admin text')
        self.assertTrue(self.page.send.isEnabled())
        self.page.send.click()
        self.wait(lambda: not self.page.compose.toPlainText())
        self.assertEqual(self.interface.sent[0][1]['destinationId'], 0xffffffff)
        self.assertIn('public admin text', self.page.transcript.toPlainText())
        self.page.compose.setPlainText('second immediate send')
        self.page.send.click()
        self.wait(lambda: '10' in self.page.status.text())
        self.assertEqual(len(self.interface.sent), 1)
        self.assertEqual(self.page.compose.toPlainText(), 'second immediate send')

    def test_retyped_draft_survives_previous_send_completion(self):
        """Keep a later edit even when it matches the submitted message byte for byte."""
        self.connect()
        self.page.recipient.setCurrentIndex(0)
        self.settle()
        self.page.compose.setPlainText('same')
        with patch.object(self.controller, 'submit', return_value=True):
            self.page.send.click()
        self.page.compose.clear()
        self.page.compose.insertPlainText('same')
        self.page._result(dict(command='send', state=self.page.state, target=self.page.target, error=False))
        self.assertEqual(self.page.compose.toPlainText(), 'same')

    def test_filter_and_recipient_switch_preserve_identity_and_clear_old_drafts(self):
        """Equal names, filters and late history cannot transfer text between private peers."""
        self.connect()
        self.page.kind.setCurrentIndex(self.page.kind.findData('dm'))
        self.settle()
        self.page.recipient.setCurrentIndex(0)
        self.settle()
        self.page.compose.setPlainText('draft for first peer')
        self.page.recipient_filter.setText('30')
        self.assertEqual(self.page.target, dict(kind='dm', node=20))
        self.assertTrue(self.page.recipient.view().isRowHidden(0))
        self.assertFalse(self.page.recipient.view().isRowHidden(1))
        self.page.recipient.setCurrentIndex(1)
        self.settle()
        self.assertEqual(self.page.target, dict(kind='dm', node=30))
        self.assertEqual(self.page.compose.toPlainText(), '')
        self.page._result(dict(command='view', state=self.page.state, error=False,
            target=dict(kind='dm', node=20), history=[dict(sender='Other', text='secret A', outgoing=False, status='received')]))
        self.assertNotIn('secret A', self.page.transcript.toPlainText())

    def test_shutdown_waits_for_an_inflight_connect_and_releases_its_only_lease(self):
        """Terminal cleanup cannot return while a pending native open can recreate a connection."""
        entered, release = threading.Event(), threading.Event()

        def opening(selection):
            """Hold the SDK constructor until the cleanup boundary has been checked."""
            entered.set()
            release.wait(3)
            return self.interface

        with patch('meshtastic_admin.open_radio', side_effect=opening):
            self.page.use_bridge.click()
            self.assertTrue(entered.wait(1))
            self.assertFalse(self.controller.shutdown())
            release.set()
            self.wait(self.controller.shutdown)
        self.assertEqual(self.interface.closed, 1)
        self.assertFalse(ownership.active_selections())

    def test_a_changed_peer_key_requires_a_new_explicit_recipient_choice(self):
        """Refreshing the cache cannot silently authorize a replacement key for the same ID."""
        self.connect()
        self.page.kind.setCurrentIndex(self.page.kind.findData('dm'))
        self.settle()
        self.page.recipient.setCurrentIndex(0)
        self.settle()
        self.page.compose.setPlainText('for original key')
        self.interface.nodesByNum[20]['user']['publicKey'] = b'c' * 32
        self.page.read.click()
        self.settle()
        self.assertIsNone(self.page.target)
        self.assertEqual(self.page.recipient.currentIndex(), -1)
        self.assertFalse(self.page.send.isEnabled())
        self.assertEqual(self.page.compose.toPlainText(), '')

    def test_shortcut_connect_and_disconnect_update_device_checkboxes(self):
        """A checked device always reflects the selected endpoint after either control path."""
        self.page.search_buttons[2].click()
        self.wait(lambda: self.page.devices.count() == 1)
        self.connect()
        self.assertEqual(self.page.devices.item(0).checkState(), Qt.CheckState.Checked)
        self.page.disconnect.click()
        self.wait(lambda: not self.page.state['connected'])
        self.assertEqual(self.page.devices.item(0).checkState(), Qt.CheckState.Unchecked)

    def test_terminal_shutdown_revokes_a_send_waiting_for_the_shared_radio(self):
        """A send not yet handed to the SDK must not survive terminal cleanup permission revocation."""
        self.connect()
        self.page.recipient.setCurrentIndex(0)
        self.settle()
        self.page.compose.setPlainText('cancel before SDK handoff')
        with ownership.operation(self.interface):
            self.page.send.click()
            self.wait(lambda: bool(self.controller.core._history))
            self.assertFalse(self.controller.shutdown())
        self.wait(self.controller.shutdown)
        self.assertEqual(self.interface.sent, [])

    def test_changing_search_disconnects_only_this_tab_and_clears_old_results(self):
        """A BT search releases this view's Wi-Fi lease while a separate bridge lease survives."""
        self.page.search_buttons[2].click()
        self.wait(lambda: self.page.devices.count() == 1)
        self.connect()
        bridge = ownership.acquire(self.selection, lambda: self.interface)
        entered, release = threading.Event(), threading.Event()

        def bluetooth_search(kind, on_found=None):
            """Hold discovery after this tab's disconnect so progress can be inspected."""
            self.assertEqual(kind, 'ble')
            entered.set()
            release.wait(3)
            return [dict(kind='ble', target='AA:BB:CC:DD:EE:FF', label='BT fixture')]

        self.controller.search = bluetooth_search
        try:
            self.page.search_buttons[0].click()
            self.assertEqual(self.page.devices.count(), 0)
            self.assertIsNone(self.page.target)
            self.assertTrue(entered.wait(1))
            self.assertIsNone(self.controller.core.interface)
            self.assertEqual(self.interface.closed, 0)
            release.set()
            self.wait(lambda: not self.controller.busy)
            self.assertEqual(self.page.devices.count(), 1)
            self.assertEqual(self.page.devices.item(0).data(Qt.ItemDataRole.UserRole)['kind'], 'ble')
            self.assertFalse(self.page.state['connected'])
            self.assertIsNone(self.controller.core.selection)
        finally:
            release.set()
            ownership.release(bridge)

    def test_partial_bluetooth_result_is_visible_before_search_finishes(self):
        """Show an unselected early result without releasing the scan's busy ownership."""
        release = threading.Event()

        def search(kind, on_found=None):
            """Publish one candidate and hold the worker before returning a later second."""
            first = dict(kind='ble', target='AA:BB:CC:DD:EE:01', label='Early radio')
            on_found(first)
            release.wait(3)
            return [first, dict(kind='ble', target='AA:BB:CC:DD:EE:02', label='Late radio')]

        self.controller.search = search
        try:
            self.page.search_buttons[0].click()
            self.wait(lambda: self.page.devices.count() == 1)
            self.assertTrue(self.controller.busy)
            self.assertIsNone(self.controller.core.selection)
            self.assertEqual(self.page.devices.item(0).checkState(), Qt.CheckState.Unchecked)
            release.set()
            self.wait(lambda: self.page.devices.count() == 2 and not self.controller.busy)
            self.factory.assert_not_called()
        finally:
            release.set()

    def test_recipient_field_opens_a_popup_and_filters_without_selecting_a_different_peer(self):
        """A field-center click must open choices while name/ID search keeps identity explicit."""
        from PySide6.QtTest import QTest
        self.connect()
        self.page.kind.setCurrentIndex(self.page.kind.findData('dm'))
        self.settle()
        self.page.recipient_filter.setText('30')
        self.assertIsNone(self.page.target)
        self.assertTrue(self.page.recipient.view().isRowHidden(0))
        self.assertFalse(self.page.recipient.view().isRowHidden(1))
        QTest.mouseClick(self.page.recipient, Qt.MouseButton.LeftButton, pos=self.page.recipient.rect().center())
        self.app.processEvents()
        self.assertTrue(self.page.recipient.view().isVisible())
        self.page.recipient.hidePopup()
        self.factory.assert_called_once()

    def test_seeded_chaos_keeps_sdk_ownership_and_recipient_binding_bounded(self):
        """Run 1,000 mixed radio-card actions without external devices or hidden forwarding."""
        self.connect()
        rng = random.Random(746027)
        for _ in range(1000):
            if self.controller.busy:
                self.settle()
            action = rng.randrange(8)
            if action == 0:
                self.page.kind.setCurrentIndex(rng.randrange(2))
            elif action == 1 and self.page.recipient.count():
                self.page.recipient.setCurrentIndex(rng.randrange(self.page.recipient.count()))
            elif action == 2:
                self.page.compose.setPlainText(rng.choice(('', '<script>/wipe</script>', '🙂' * 56, 'test')))
            elif action == 3:
                self.page.recipient_filter.setText(rng.choice(('', 'same', '20', '30', 'absent')))
            elif action == 4:
                self.page.send.click()
            elif action == 5:
                self.page.read.click()
            elif action == 6:
                self.page.clear.click()
            else:
                self.page.search_buttons[rng.randrange(3)].click()
            self.app.processEvents()
            self.assertLessEqual(len(ownership.active_selections()), 1)
            self.assertEqual(self.page.target, self.page.recipient.currentData())
        self.settle()
        for _, arguments in self.interface.sent:
            self.assertIn(arguments['destinationId'], (20, 30, 0xffffffff))
        self.assertEqual(self.factory.call_count, 1)


if __name__ == '__main__':
    unittest.main()
