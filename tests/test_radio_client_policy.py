"""Reject broadcast destinations even when callers bypass the bridge form."""
import base64
import unittest
from unittest.mock import Mock

from radio_client import RadioClient


class RadioClientPolicyTests(unittest.TestCase):
    def test_direct_private_sdk_respects_the_same_stop_guard(self):
        """A revoked private handoff never reaches the direct SDK adapter."""
        radio = RadioClient(lambda packet: None)
        interface = radio.interface = Mock()
        interface.sendData.return_value.id = 17
        key = base64.b64encode(b'k' * 32).decode()
        radio.snapshot = Mock(return_value=dict(connected=True, radio_id=10, nodes=[dict(id=20, key=key)]))
        try:
            radio.private_guard = lambda: False
            with self.assertRaisesRegex(ConnectionError, 'revoked'):
                radio.send_private(10, 20, key, 'private text')
            interface.sendData.assert_not_called()
            radio.private_guard = lambda: True
            self.assertEqual(radio.send_private(10, 20, key, 'private text'), 17)
            self.assertTrue(interface.sendData.call_args.kwargs['pkiEncrypted'])
        finally:
            radio.close()

    def test_public_briar_sdk_sends_clean_text_on_primary(self):
        """Keep the chosen attribution and every code point in the actual SDK payload."""
        from public_bridge import split_text
        radio = RadioClient(lambda packet: None)
        interface = radio.interface = Mock()
        radio.snapshot = Mock(return_value=dict(connected=True, radio_id=10,
            channels=[dict(index=0, fingerprint='fixture')]))
        try:
            for text in ('qwen: /', '[briar] qwen: 👍', '[Briar] user text',
                         'qwen: ' + '\u041f\u0440\u0438\u0432\u0435\u0442 🌍 ' * 80):
                interface.sendData.reset_mock()
                for frame in split_text(text, 'a' * 24):
                    radio.send_public(('forum', 10, 0, 'fixture'), frame, lambda: True)
                calls = interface.sendData.call_args_list
                self.assertTrue(all(len(call.args[0]) <= 220 for call in calls))
                self.assertEqual(''.join(call.args[0].decode() for call in calls), text)
                self.assertTrue(all(call.kwargs['destinationId'] == 0xffffffff
                    and call.kwargs['channelIndex'] == 0 for call in calls))
        finally:
            radio.close()

    def test_public_destinations_never_reach_the_sdk(self):
        """A direct caller cannot turn the private-only adapter into a broadcast transport."""
        radio = RadioClient(lambda packet: None)
        interface = radio.interface = Mock()
        try:
            for recipient in (0, 0xffffffff, True, 'all', 10):
                with self.subTest(recipient=recipient):
                    with self.assertRaises(ValueError):
                        radio.send_private(10, recipient, 'fixture-key', 'private text')
            interface.sendData.assert_not_called()
        finally:
            radio.close()
