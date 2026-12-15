"""Verify public presentation and that only readable text reaches native chats."""
import unittest
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

from public_bridge import PublicBridge, PublicSettings, radio_text
from message_attribution import forwarded_message, mesh_text


class ForwardedTextTests(unittest.IsolatedAsyncioTestCase):
    def test_private_attribution_and_decoded_text_fallback(self):
        """Keep real message content and independently apply each presentation switch."""
        message = '\u041f\u0440\u0438\u0432\u0435\u0442'
        for source, sender in [('Briar', 'Alice'), ('Bitchat', 'Bob'), ('Meshtastic', 'a1b2')]:
            options = PublicSettings(show_tag=True, show_nickname=True)
            self.assertEqual(forwarded_message(message, source, sender, options),
                             f'[{source.lower()}] {sender}: {message}')
            self.assertEqual(forwarded_message(' ', source, sender, options), '')
        packet = dict(decoded=dict(portnum=1, text='', payload=message.encode()))
        self.assertEqual(mesh_text(packet), message)
        packet['decoded']['portnum'] = 'POSITION_APP'
        self.assertEqual(mesh_text(packet), '')

    async def test_four_presentations_both_directions_and_networks(self):
        """Source and nickname switches independently affect only new visible text."""
        for network in ('Bitchat', 'Briar'):
            for tag in (False, True):
                for nickname in (False, True):
                    state = AsyncMock(return_value=dict(connected=True, radio_id=10,
                        channels=[dict(index=0, fingerprint='fixture')]))
                    route = PublicBridge(network, AsyncMock(), AsyncMock(), state)
                    await route.configure(dict(enabled=True, source='source', channel=0,
                        show_tag=tag, show_nickname=nickname))
                    self.assertTrue(route.chat('native-id', 'author', 'qwen', '/', source='source'))
                    prefix = (f'[{network.lower()}] ' if tag else '') + ('qwen: ' if nickname else '')
                    self.assertEqual(radio_text(route.queues[route.scope][0]['text']), prefix + '/')
                    self.assertTrue(route.radio(dict(id=1, to=0xffffffff, channel=0,
                        **{'from': 20}, decoded=dict(portnum=1, text='..')), 'Shadowherobrine'))
                    reverse = ('[meshtastic] ' if tag else '') + ('Shadowherobrine: ' if nickname else '')
                    self.assertEqual(radio_text(route.queues[route.scope][1]['text']), reverse + '..')

    async def test_format_change_preserves_pending_work_and_native_cursor(self):
        """A live presentation toggle must not reset scopes, batches or queue bodies."""
        route = PublicBridge('Briar', AsyncMock(), AsyncMock(), AsyncMock(return_value=dict(
            connected=True, radio_id=10, channels=[dict(index=0, fingerprint='fixture')])))
        await route.configure(dict(enabled=True, source='source', channel=0))
        route.chat('one', 'author', 'qwen', '.', source='source')
        before, epoch = list(route.queues[route.scope]), route.epoch
        await route.configure(dict(asdict(route.settings), show_tag=True, show_nickname=False))
        self.assertEqual(route.epoch, epoch)
        self.assertEqual(list(route.queues[route.scope]), before)
        route.chat('two', 'author', 'qwen', '..', source='source')
        self.assertEqual(radio_text(route.queues[route.scope][-1]['text']), '[briar] ..')

    def test_legacy_mesh_envelope_and_defaults(self):
        """Remove recognized legacy framing and preserve default presentation settings."""
        self.assertFalse(PublicSettings.read({}).show_tag)
        self.assertTrue(PublicSettings.read({}).show_nickname)
        text = '[MB1:24cdae17923fcd584d17d517:1/1] [Mesh] Shadowherobrine: /'
        self.assertEqual(radio_text(text), 'Shadowherobrine: /')
        self.assertEqual(radio_text('Sender: [MB:24cdae17923fcd584d17d517:1/] '
                                    '\u041f\u0440\u0438\u0432\u0435\u0442 \U0001f44b'),
                         'Sender: \u041f\u0440\u0438\u0432\u0435\u0442 \U0001f44b')
        self.assertEqual(radio_text('Literally [Mesh] and MB1:example'), 'Literally [Mesh] and MB1:example')
        for key in ('show_tag', 'show_nickname'):
            with self.assertRaises(ValueError):
                PublicSettings.read({key: 'false'})

    async def test_actual_chat_adapter_omits_origin_metadata(self):
        """Keep bridge framing out of the text submitted to the native chat."""
        text = '[MB1:24cdae17923fcd584d17d517:1/1] [Mesh] Shadowherobrine: /'
        public = SimpleNamespace(active=True, epoch=1, settings=PublicSettings(source='source'))
        try:
            from bridge_engine import BridgeEngine
        except ImportError:
            from gui.core.desktop import DesktopSession
            ble = SimpleNamespace(connected=True, build_packet=lambda kind, payload, **kw: payload,
                _broadcast_packet=AsyncMock(return_value=True))
            received = []
            session = SimpleNamespace(public_bridge=public, ble=ble,
                _receive_chat=lambda *args, **kwargs: received.append(args))
            await DesktopSession._public_send_chat(session, 'source', text, 'operation')
            self.assertEqual(ble._broadcast_packet.call_args.args[0], b'Shadowherobrine: /')
            self.assertEqual(received[0][2], 'Shadowherobrine: /')
        else:
            backend = SimpleNamespace(send_forum=AsyncMock())
            session = SimpleNamespace(public_bridge=public, backend=backend)
            await BridgeEngine._public_send_chat(session, 'source', text, 'operation')
            backend.send_forum.assert_awaited_once_with('source', 'Shadowherobrine: /', 'operation')
