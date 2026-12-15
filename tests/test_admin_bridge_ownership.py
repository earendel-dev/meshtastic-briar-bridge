"""Verify the actual Briar radio adapter can share an administrator connection."""
import unittest
from unittest.mock import patch

from meshtastic_admin import RadioChat
from radio_client import RadioClient
from test_meshtastic_admin import InterfaceFixture
from radio_ownership import active_selections


class BridgeOwnershipTests(unittest.TestCase):
    def test_bridge_adapter_shares_admin_connection_and_closes_only_its_lease(self):
        """Bridge adapter teardown cannot close an independently retained admin view."""
        interface = InterfaceFixture()
        selection = dict(kind='wifi', address='fixture-shared-bridge')
        arrivals = []
        chat, radio = RadioChat(), RadioClient(arrivals.append)
        try:
            with patch('meshtastic_admin.open_radio', return_value=interface), \
                    patch.object(radio, '_open_interface', side_effect=AssertionError('Second connection')):
                chat.connect(selection)
                state = radio.connect(selection)
                self.assertTrue(state['connected'])
                self.assertIs(radio.interface, chat.interface)
                chat.send(dict(kind='channel', index=0), 'administrator public text', 10)
                self.assertEqual(arrivals, [])
                radio.close_transport()
                self.assertTrue(chat.snapshot()['connected'])
                self.assertEqual(interface.closed, 0)
        finally:
            radio.close()
            chat.close()
        self.assertEqual(interface.closed, 1)
        self.assertFalse(active_selections())


if __name__ == '__main__':
    unittest.main()
