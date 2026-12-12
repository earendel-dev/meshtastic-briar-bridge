"""Exercise real Qt selection and reserve controls without a physical protocol owner."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QGroupBox
from gui.bridge_dashboard import BridgeDashboard, NodeCard
from gui.public_controls import PublicControls

APP = QApplication.instance() or QApplication([])


class DashboardTests(unittest.TestCase):
    """Verify visible disabled reserve state, explicit activation and endpoint isolation."""
    def dashboard(self):
        """Show actual widgets under an inert empty private group."""
        value = BridgeDashboard('Briar', QGroupBox('Private'), PublicControls('Briar'))
        value.resize(1400, 1000)
        value.show()
        APP.processEvents()
        self.addCleanup(value.close)
        return value

    def test_reserve_stays_visible_gray_and_retains_independent_draft(self):
        """Disabling the reserve leaves its configuration on screen without allowing actions."""
        view = self.dashboard()
        reserve = view.nodes['reserve']
        self.assertTrue(reserve.isVisible())
        self.assertFalse(reserve.isEnabled())
        reserve.saved = dict(selection=dict(kind='serial', address='COM8'), channel=2, peer=40)
        reserve.add_devices([reserve.saved['selection']])
        view.reserve_switch.setChecked(True)
        APP.processEvents()
        self.assertTrue(reserve.isEnabled())
        view.reserve_switch.setChecked(False)
        APP.processEvents()
        self.assertTrue(reserve.isVisible())
        self.assertFalse(reserve.isEnabled())
        self.assertEqual(reserve.profile()['peer'], 40)
        self.assertEqual(reserve.profile()['channel'], 2)
        self.assertEqual(view.nodes['primary'].profile(), {})

    def test_new_endpoint_cannot_inherit_old_channel_or_recipient(self):
        """Discovery does not select a radio and explicit replacement revokes old evidence."""
        first, second = dict(kind='serial', address='COM5'), dict(kind='serial', address='COM8')
        card = NodeCard('primary', lambda x: x, dict(selection=first, channel=1, peer=20))
        self.addCleanup(card.close)
        card.add_devices([second])
        card.endpoint.setCurrentIndex(card.endpoint.findData(second))
        card.endpoint.activated.emit(card.endpoint.currentIndex())
        self.assertEqual(card.profile()['channel'], -1)
        self.assertEqual(card.profile()['peer'], 0)
        self.assertFalse(card.use.isEnabled())
        chosen = []
        card.activate.connect(lambda *args: chosen.append(args))
        card.use.click()
        self.assertEqual(chosen, [])

    def test_progressive_discovery_updates_the_name_without_reselecting(self):
        """One Wi-Fi endpoint keeps its choice and draft as discovery enriches its label."""
        card = NodeCard('primary', str)
        self.addCleanup(card.close)
        hint = dict(kind='tcp', target='radio.example', label='Meshtastic-2', discovery='mdns')
        verified = dict(kind='wifi', address='RADIO.example', port=4403,
                        name='Configured name', label='Configured name — RADIO.example:4403 (Wi-Fi)')
        other_port = dict(verified, port=4404, label='A separate endpoint')
        card.add_devices([hint, verified, other_port, hint])
        self.assertEqual(card.endpoint.count(), 2)
        self.assertEqual(card.endpoint.currentIndex(), -1)
        card.endpoint.setCurrentIndex(card.endpoint_index(hint))
        card.endpoint.activated.emit(card.endpoint.currentIndex())
        card.result(dict(connected=True, radio_id=10, radio_name='Verified owner',
                         channels=[dict(index=1, name='Room', fingerprint='fingerprint')],
                         nodes=[dict(id=20, name='Recipient', key='fixture')]))
        card.channel.setCurrentIndex(card.channel.findData(1))
        card.peer.setCurrentIndex(card.peer.findData(20))
        card.add_devices([hint, verified])
        self.assertEqual(card.endpoint.count(), 2)
        self.assertIn('Verified owner', card.endpoint.currentText())
        self.assertEqual(card.profile()['radio_id'], 10)
        self.assertEqual(card.profile()['channel'], 1)
        self.assertEqual(card.profile()['peer'], 20)
        card.query('refresh')
        card.endpoint.setCurrentIndex(card.endpoint_index(other_port))
        card.endpoint.activated.emit(card.endpoint.currentIndex())
        card.result(dict(connected=True, radio_id=10, radio_name='Previous owner'), selection=hint)
        self.assertEqual(card.endpoint.currentText(), other_port['label'])
        self.assertEqual(card.state, {})

    def test_refresh_focus_does_not_fill_the_reserve_switch(self):
        """The focus outline stays transparent over the switch text during Refresh."""
        view = self.dashboard()
        view.setStyleSheet('QWidget { background-color: #101b10; color: #00ff00; }')
        view.activateWindow()
        card = view.nodes['primary']
        selection = dict(kind='serial', address='COM5')
        card.add_devices([selection])
        card.endpoint.setCurrentIndex(card.endpoint_index(selection))
        card.endpoint.activated.emit(card.endpoint.currentIndex())
        card.refresh.setFocus(Qt.FocusReason.TabFocusReason)
        APP.processEvents()
        switch = view.reserve_switch
        unfocused = switch.grab().toImage()
        card.refresh.click()
        self.assertTrue(card.busy)
        switch.setFocus(Qt.FocusReason.TabFocusReason)
        APP.processEvents()
        self.assertTrue(switch.hasFocus())
        focused = switch.grab().toImage()
        x, y = focused.width() - 7, focused.height() // 2
        self.assertEqual(focused.pixelColor(x, y), unfocused.pixelColor(x, y))
        self.assertNotEqual(focused.pixelColor(x, y).name(), '#ffffff')

    def test_one_shot_requires_running_public_route_and_matching_mode(self):
        """An idle application cannot arm a public batch through the visible action."""
        public = PublicControls('Briar')
        self.addCleanup(public.close)
        public.enabled.setChecked(True)
        public.mode.setCurrentIndex(public.mode.findData('once'))
        self.assertFalse(public.sync.isEnabled())
        public.set_running(True)
        self.assertTrue(public.sync.isEnabled())
        public.mode.setCurrentIndex(public.mode.findData('automatic'))
        self.assertFalse(public.sync.isEnabled())
        public.mode.setCurrentIndex(public.mode.findData('once'))
        public.set_running(False)
        self.assertFalse(public.sync.isEnabled())


if __name__ == '__main__':
    unittest.main()
