"""Verify shared radio ownership and independent administrator conversations without RF."""
import base64
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from meshtastic.protobuf import channel_pb2

import radio_ownership as ownership
from meshtastic_admin import RadioChat


class InterfaceFixture:
    """Record SDK handoffs and connection lifetime while exposing real cache shapes."""

    def __init__(self, number=10):
        """Provide a public channel and two remote nodes with distinct PKI identities."""
        self.myInfo = SimpleNamespace(my_node_num=number)
        self.nodesByNum = {number: dict(num=number, user=dict(shortName='local')),
            20: dict(num=20, user=dict(longName='same name', publicKey=b'a' * 32)),
            30: dict(num=30, user=dict(longName='same name', publicKey=b'b' * 32))}
        primary = channel_pb2.Channel(index=0, role=1)
        primary.settings.name = 'Public'
        self.localNode = SimpleNamespace(channels=[primary])
        self.isConnected = threading.Event()
        self.isConnected.set()
        self._wantExit = False
        self.sent = []
        self.closed = 0
        self.sendHeartbeat = Mock()

    def sendData(self, payload, **kwargs):
        """Return local acceptance and deliver an immediate fixture ACK for private packets."""
        self.sent.append((payload, kwargs))
        if kwargs.get('onResponse'):
            kwargs['onResponse'](dict(decoded=dict(routing={})))
        return SimpleNamespace(id=len(self.sent))

    def close(self):
        """Mark only this native fixture as closed, making duplicate ownership visible."""
        self.closed += 1
        self._wantExit = True
        self.isConnected.clear()


class AdministratorChatTests(unittest.TestCase):
    """Exercise actual encrypted history, packet admission and SDK argument boundaries."""

    def setUp(self):
        """Create a unique radio endpoint with no native network activity."""
        self.selection = dict(kind='tcp', target='fixture-radio')
        self.interface = InterfaceFixture()
        self.factory = patch('meshtastic_admin.open_radio', return_value=self.interface).start()
        self.chat = RadioChat()
        self.chat.connect(self.selection)
        self.target = dict(kind='dm', node=20)
        self.key = base64.b64encode(b'a' * 32).decode()

    def tearDown(self):
        """Release every test lease before restoring the native factory boundary."""
        self.chat.close()
        patch.stopall()
        self.assertFalse(ownership.active_selections())

    def incoming(self, sender=20, destination=10, text='private payload', packet_id=1):
        """Build a text packet with the same numeric fields as the supported SDK."""
        return dict(id=packet_id, **{'from': sender, 'to': destination}, channel=0,
                    pkiEncrypted=destination != 0xffffffff,
                    decoded=dict(portnum='TEXT_MESSAGE_APP', text=text))

    def test_bridge_and_chat_share_exactly_one_connection_and_independent_lifetimes(self):
        """Chat release must preserve a bridge lease and bridge release must preserve chat."""
        bridge = ownership.acquire(dict(kind='wifi', address='fixture-radio', port=4403), Mock())
        self.assertIs(bridge, self.interface)
        self.assertEqual(self.factory.call_count, 1)
        self.chat.disconnect()
        self.assertEqual(self.interface.closed, 0)
        self.chat.connect(self.selection)
        ownership.release(bridge)
        self.assertEqual(self.interface.closed, 0)
        self.chat.send(self.target, 'admin text', 10, self.key)
        self.assertEqual(self.interface.sent[0][0], b'admin text')

    def test_distinct_radios_keep_connections_and_histories_independent(self):
        """The same node and channel identifiers on another radio cannot expose old history."""
        self.chat._receive(self.incoming(), self.interface)
        second = InterfaceFixture(40)
        with patch('meshtastic_admin.open_radio', return_value=second):
            self.chat.connect(dict(kind='tcp', target='another-radio'))
        self.assertEqual(self.chat.history(self.target), [])
        self.chat._receive(self.incoming(destination=40, text='second account'), second)
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], ['second account'])

    def test_public_and_private_sends_use_separate_sdk_destinations(self):
        """Public channel sends never become private bridge submissions or request broadcast ACKs."""
        self.chat.send(dict(kind='channel', index=0), '<script>/bridge</script>', 10)
        payload, arguments = self.interface.sent[0]
        self.assertEqual(payload, b'<script>/bridge</script>')
        self.assertEqual(arguments['destinationId'], 0xffffffff)
        self.assertEqual(arguments['channelIndex'], 0)
        self.assertFalse(arguments['wantAck'])
        self.assertNotIn('pkiEncrypted', arguments)
        self.chat._last_send.clear()
        self.chat.send(self.target, 'private', 10, self.key)
        arguments = self.interface.sent[1][1]
        self.assertEqual(arguments['destinationId'], 20)
        self.assertEqual(arguments['publicKey'], b'a' * 32)
        self.assertTrue(arguments['pkiEncrypted'])
        self.assertEqual(self.chat.history(self.target)[0]['status'], 'acknowledged')

    def test_changed_keys_wrong_radio_and_oversize_never_reach_sdk(self):
        """Frozen UI choices cannot silently downgrade PKI or send through a replacement radio."""
        for target, radio, key, text in ((self.target, 11, self.key, 'a'),
                (self.target, 10, '', 'a'), (self.target, 10, base64.b64encode(b'b' * 32).decode(), 'a'),
                (dict(kind='dm', node=0xffffffff), 10, self.key, 'a'),
                (dict(kind='channel', index=7), 10, '', 'a'), (self.target, 10, self.key, '🙂' * 56)):
            with self.subTest(target=target, radio=radio, length=len(text)):
                with self.assertRaises(ValueError):
                    self.chat.send(target, text, radio, key)
        self.assertEqual(self.interface.sent, [])

    def test_packet_admission_and_identity_scoped_encrypted_history(self):
        """Unrelated callbacks, wrong recipients, controls and replays never populate a conversation."""
        packet = self.incoming()
        self.chat._receive(packet, object())
        self.chat._receive(self.incoming(destination=99), self.interface)
        self.chat._receive(dict(packet, decoded=dict(portnum='ADMIN_APP', text='control')), self.interface)
        self.assertEqual(self.chat.history(self.target), [])
        self.chat._receive(packet, self.interface)
        self.chat._receive(packet, self.interface)
        self.chat._receive(self.incoming(sender=30, text='other identity'), self.interface)
        self.chat._receive(self.incoming(destination=0xffffffff, text='public', packet_id=3), self.interface)
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], ['private payload'])
        self.assertEqual([row['text'] for row in self.chat.history(dict(kind='dm', node=30))], ['other identity'])
        self.assertEqual([row['text'] for row in self.chat.history(dict(kind='channel', index=0))], ['public'])
        self.assertTrue(all(b'private payload' not in row['sealed'] for row in self.chat._history))
        self.chat.clear(self.target)
        self.assertEqual(self.chat.history(self.target), [])
        self.assertEqual(len(self.chat.history(dict(kind='dm', node=30))), 1)

    def test_same_packet_number_is_independent_across_conversations_and_rekey(self):
        """Deduplicate retransmissions only within the original authenticated scope."""
        primary = dict(kind='channel', index=0)
        public = self.incoming(destination=0xffffffff, text='channel message')
        private = self.incoming(text='private message')
        for packet in (public, public, private, private):
            self.chat._receive(packet, self.interface)
        self.assertEqual([row['text'] for row in self.chat.history(primary)], ['channel message'])
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], ['private message'])

        self.interface.nodesByNum[20]['user']['publicKey'] = b'c' * 32
        updated = self.incoming(text='after changing the conversation key')
        self.chat._receive(updated, self.interface)
        self.chat._receive(updated, self.interface)
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], [updated['decoded']['text']])

    def test_clear_with_stale_identity_preserves_history(self):
        """A queued clear must match the selected radio and peer key."""
        self.chat._receive(self.incoming(), self.interface)
        for radio, key, message in (
                (11, self.key, 'Radio changed'),
                (10, base64.b64encode(b'b' * 32).decode(), 'Private recipient key changed')):
            with self.assertRaisesRegex(ValueError, message):
                self.chat.clear(self.target, radio, key)
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], ['private payload'])
        self.chat.clear(self.target, 10, self.key)
        self.assertEqual(self.chat.history(self.target), [])

    def test_failed_handoff_remains_uncertain_and_does_not_auto_retry(self):
        """A lost SDK result is visible as uncertain and cannot trigger implicit retransmission."""
        with patch.object(self.interface, 'sendData', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.chat.send(self.target, 'unknown delivery', 10, self.key)
        self.assertEqual(self.chat.history(self.target)[0]['status'], 'uncertain')
        with self.assertRaises(ValueError):
            self.chat.send(self.target, 'unknown delivery', 10, self.key)
        self.assertEqual(self.interface.sent, [])

    def test_remote_node_label_cannot_reorder_the_confirmed_radio_identity(self):
        """Strip display controls without altering the Meshtastic ID or its PKI key."""
        from bridge_supervision import radio_snapshot

        name = '\u041c\u043e\u0441\u0442 \u0645\u0631\u062d\u0628\u0627'
        user = self.interface.nodesByNum[self.target['node']]['user']
        user['longName'] = '\u202e' + name + '\u2066\u0007\n node'
        expected = dict(id=self.target['node'], name=name + ' node', key=self.key)
        for state in (self.chat.snapshot(), radio_snapshot(self.interface)):
            self.assertEqual(next(row for row in state['nodes'] if row['id'] == self.target['node']), expected)
        self.chat._receive(self.incoming(), self.interface)
        self.assertEqual(self.chat.history(self.target)[0]['sender'], expected['name'])

    def test_administrator_dm_requires_pki_and_rejects_a_different_reported_key(self):
        """Preserve broadcasts and PKI-only firmware reports while rejecting legacy direct text."""
        from google.protobuf.json_format import MessageToDict
        from meshtastic.protobuf import mesh_pb2

        legacy = self.incoming(text='legacy', packet_id=91)
        legacy.pop('pkiEncrypted')
        self.chat._receive(legacy, self.interface)
        self.chat._receive(dict(legacy, pkiEncrypted=False, publicKey=self.key), self.interface)
        self.chat._receive(dict(legacy, pkiEncrypted='true', publicKey=self.key), self.interface)
        self.chat._receive(dict(legacy, pkiEncrypted=True, publicKey=b'c' * 32), self.interface)
        self.chat._receive(dict(legacy, pkiEncrypted=True, publicKey=''), self.interface)
        self.chat._receive(self.incoming(sender=40, text='unknown PKI key'), self.interface)
        self.assertEqual(self.chat.history(self.target), [])
        first = mesh_pb2.MeshPacket(id=91, to=10, pki_encrypted=True, public_key=b'a' * 32)
        setattr(first, 'from', 20)
        first.decoded.portnum = 1
        first.decoded.payload = b'authenticated'
        packet = MessageToDict(first)
        packet['decoded']['text'] = first.decoded.payload.decode()
        self.chat._receive(packet, self.interface)
        self.chat._receive(self.incoming(text='PKI without an optional packet key', packet_id=92), self.interface)
        self.chat._receive(self.incoming(destination=0xffffffff, text='ordinary broadcast', packet_id=93), self.interface)
        self.assertEqual([item['text'] for item in self.chat.history(self.target)],
                         ['authenticated', 'PKI without an optional packet key'])
        history = self.chat.history(dict(kind='channel', index=0))
        self.assertEqual([item['text'] for item in history], ['ordinary broadcast'])

    def test_failed_connection_keeps_explicit_selection_for_bounded_recovery(self):
        """A failed reconnect does not forget the endpoint or create a tight retry loop."""
        self.chat.disconnect()
        with patch('meshtastic_admin.open_radio', side_effect=ConnectionError) as opening:
            with self.assertRaises(ConnectionError):
                self.chat.connect(self.selection)
            self.assertEqual(self.chat.selection, self.selection)
            self.chat.poll()
            self.assertEqual(opening.call_count, 1)
        self.chat.disconnect()
        self.assertFalse(self.chat.poll()['connected'])

    def test_busy_channel_blocks_admin_handoff_without_consuming_history(self):
        """Administrator actions respect channel utilization without changing bridge authorization."""
        self.interface.nodesByNum[10]['deviceMetrics'] = dict(channelUtilization=50)
        with self.assertRaises(ValueError):
            self.chat.send(self.target, 'wait for airtime', 10, self.key)
        self.assertEqual(self.interface.sent, [])
        self.assertEqual(self.chat.history(self.target), [])

    def test_reused_peer_ids_and_changed_channel_keys_cannot_read_previous_history(self):
        """A replacement PKI or channel key gets a fresh conversation namespace."""
        self.chat._receive(self.incoming(text='original private'), self.interface)
        self.chat._receive(self.incoming(destination=0xffffffff, packet_id=2, text='original channel'), self.interface)
        self.interface.nodesByNum[20]['user']['publicKey'] = b'c' * 32
        self.assertEqual(self.chat.history(self.target), [])
        self.interface.localNode.channels[0].settings.psk = b'new channel key'
        self.assertEqual(self.chat.history(dict(kind='channel', index=0)), [])
        self.interface.nodesByNum[20]['user']['publicKey'] = b'a' * 32
        self.assertEqual(self.chat.history(self.target)[0]['text'], 'original private')

    def test_primary_rekey_hides_history_and_refuses_a_stale_inheriting_channel(self):
        """A secondary without its own PSK must follow the selected primary key."""
        secondary = channel_pb2.Channel(index=1, role=2)
        self.interface.localNode.channels.append(secondary)
        primary = self.interface.localNode.channels[0]
        primary.settings.psk = b'a' * 32
        row = next(row for row in self.chat.snapshot()['channels'] if row['index'] == 1)
        target = dict(kind='channel', index=1, fingerprint=row['fingerprint'])
        packet = dict(self.incoming(destination=0xffffffff, text='old channel member'), channel=1)
        self.chat._receive(packet, self.interface)
        self.assertEqual([item['text'] for item in self.chat.history(target)], ['old channel member'])
        primary.settings.psk = b'b' * 32
        self.assertEqual(self.chat.history(target), [])
        self.chat._receive(dict(packet, id=2, _radio_scope=(10, 1, target['fingerprint'])), self.interface)
        self.assertEqual(self.chat.history(target), [])
        with self.assertRaisesRegex(ValueError, 'Channel unavailable'):
            self.chat.send(target, 'draft under the old channel key', 10)
        self.assertEqual(self.interface.sent, [])

    def test_channel_rekey_while_waiting_for_the_sdk_lock_is_refused(self):
        """Repeat the identity check at the constrained hardware handoff."""
        from contextlib import contextmanager
        row = self.chat.snapshot()['channels'][0]
        target = dict(kind='channel', index=0, fingerprint=row['fingerprint'])

        @contextmanager
        def rekey(_interface):
            """Simulate an earlier radio mutation completing before this send."""
            self.interface.localNode.channels[0].settings.psk = b'c' * 32
            yield

        with patch('meshtastic_admin.ownership.operation', side_effect=rekey):
            with self.assertRaisesRegex(ValueError, 'Radio changed'):
                self.chat.send(target, 'draft before channel replacement', 10)
        self.assertEqual(self.interface.sent, [])

    def test_pending_connection_does_not_block_registry_reads_or_open_twice(self):
        """Concurrent views wait for one constructor without blocking unrelated GUI discovery."""
        self.chat.disconnect()
        entered, finish, listed = threading.Event(), threading.Event(), threading.Event()
        interface = InterfaceFixture()
        results = []

        def opening():
            """Hold only this endpoint's connection slot until both views are waiting."""
            entered.set()
            finish.wait(3)
            return interface

        def attaching():
            """Acquire one counted lease using the same pending endpoint."""
            results.append(ownership.acquire(self.selection, opening))

        def reading():
            """Read discovery exclusions while the SDK constructor is still blocked."""
            ownership.active_selections()
            listed.set()

        first = threading.Thread(target=attaching)
        second = threading.Thread(target=attaching)
        reader = threading.Thread(target=reading)
        first.start()
        self.assertTrue(entered.wait(1))
        second.start()
        reader.start()
        try:
            self.assertTrue(listed.wait(1), 'Registry reads blocked behind SDK I/O')
        finally:
            finish.set()
            first.join(3)
            second.join(3)
            reader.join(3)
        self.assertEqual(results, [interface, interface])
        ownership.release(results[0])
        self.assertEqual(interface.closed, 0)
        ownership.release(results[1])
        self.assertEqual(interface.closed, 1)

    def test_slow_readiness_does_not_block_another_transport_or_discovery(self):
        """An existing lease may be checking readiness over a busy pipe."""
        entered, resume = threading.Event(), threading.Event()
        selection = dict(kind='serial', address='COM34')
        other = InterfaceFixture(number=40)

        def check():
            """Hold one endpoint's readiness response while discovery and COM proceed."""
            entered.set()
            return resume.wait(4)

        with patch.object(self.interface.isConnected, 'is_set', side_effect=check):
            with ThreadPoolExecutor(max_workers=3) as executor:
                attached = executor.submit(ownership.acquire, self.selection, lambda: self.fail('Second SDK'))
                connect = None
                try:
                    self.assertTrue(entered.wait(1))
                    rows = executor.submit(ownership.active_selections)
                    connect = executor.submit(ownership.acquire, selection, lambda: other)
                    self.assertTrue(rows.result(1))
                    self.assertIs(connect.result(1), other)
                finally:
                    resume.set()
                    ownership.release(attached.result(3))
                    if connect is not None:
                        ownership.release(connect.result(3))

    def test_replacement_waits_for_old_socket_close_and_stale_release_is_harmless(self):
        """A late old-owner cleanup cannot close a replacement or overlap native socket lifetimes."""
        entered, release, replacing, opened = (threading.Event() for _ in range(4))
        original_close = self.interface.close
        replacement = InterfaceFixture()
        leases = []

        def closing():
            """Keep the old native transport alive until replacement ordering is checked."""
            entered.set()
            release.wait(3)
            original_close()

        def factory():
            """Observe the actual point where a new SDK connection would be created."""
            opened.set()
            return replacement

        def acquire_replacement():
            """Wait on the endpoint closing gate from another independent owner."""
            replacing.set()
            leases.append(ownership.acquire(self.selection, factory))

        with patch.object(self.interface, 'close', side_effect=closing):
            retiring = threading.Thread(target=self.chat.disconnect)
            retiring.start()
            self.assertTrue(entered.wait(1))
            acquiring = threading.Thread(target=acquire_replacement)
            acquiring.start()
            self.assertTrue(replacing.wait(1))
            try:
                self.assertFalse(opened.wait(.05))
                self.assertEqual(ownership.active_selections(), [])
            finally:
                release.set()
                retiring.join(3)
                acquiring.join(3)
        self.assertEqual(leases, [replacement])
        ownership.release(self.interface)
        self.assertEqual(self.interface.closed, 1)
        self.assertEqual(replacement.closed, 0)
        ownership.release(replacement)
        self.assertEqual(replacement.closed, 1)

    def test_sdk_receive_callbacks_never_wait_for_the_chat_operation_lock(self):
        """A publisher must progress while another radio constructor owns the chat lock."""
        delivered = threading.Event()
        foreign = InterfaceFixture(number=99)
        packet = self.incoming(text='nonblocking private ingress', packet_id=901)

        def publish():
            """Deliver foreign and owned packets on one simulated SDK publisher thread."""
            self.chat._receive(packet, foreign)
            self.chat._receive(packet, self.interface)
            delivered.set()

        worker = threading.Thread(target=publish)
        try:
            with self.chat._lock:
                worker.start()
                self.assertTrue(delivered.wait(1), 'SDK publisher waited on the chat operation lock')
                self.assertNotIn(b'nonblocking private ingress', self.chat._events[0][1])
        finally:
            worker.join(2)
        self.assertEqual([row['text'] for row in self.chat.history(self.target)], ['nonblocking private ingress'])

    def test_sdk_ack_callback_never_waits_for_a_radio_change_or_send_lock(self):
        """A late receipt must not stall configuration responses for another SDK interface."""
        callback = []

        def submit(payload, **kwargs):
            """Retain a real response callback until the operation lock is deliberately held."""
            callback.append(kwargs['onResponse'])
            return SimpleNamespace(id=77)

        with patch.object(self.interface, 'sendData', side_effect=submit):
            self.chat.send(self.target, 'receipt boundary', 10, self.key)
        delivered = threading.Event()

        def acknowledge():
            """Simulate the shared SDK publisher delivering a routing response."""
            callback[0](dict(decoded=dict(routing={})))
            delivered.set()

        worker = threading.Thread(target=acknowledge)
        try:
            with self.chat._lock:
                worker.start()
                self.assertTrue(delivered.wait(1), 'SDK receipt waited on the chat operation lock')
        finally:
            worker.join(2)
        self.assertEqual(self.chat.history(self.target)[0]['status'], 'acknowledged')

    def test_deferred_ingress_is_encrypted_bounded_and_cleared_with_its_key(self):
        """A busy radio operation cannot turn SDK callbacks into an unbounded plaintext buffer."""
        marker = 'ephemeral ingress payload'
        for number in range(1005):
            self.chat._receive(self.incoming(text=marker, packet_id=number), self.interface)
        self.assertLessEqual(len(self.chat._events), 1000)
        self.assertLessEqual(self.chat._event_bytes, 1024 * 1024)
        self.assertTrue(all(marker.encode() not in sealed for _, sealed in self.chat._events))
        previous_cipher = self.chat._event_cipher
        self.chat.clear()
        self.assertEqual(list(self.chat._events), [])
        self.assertEqual(self.chat._event_bytes, 0)
        self.assertIsNot(previous_cipher, self.chat._event_cipher)
        self.assertEqual(self.chat.history(self.target), [])


if __name__ == '__main__':
    unittest.main()
