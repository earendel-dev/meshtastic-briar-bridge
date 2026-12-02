"""Exercise actual bounded service routing and single-slot device readback without RF."""
import base64
from copy import deepcopy
from types import SimpleNamespace
import threading
import unittest
from meshtastic.protobuf import channel_pb2
from bridge_supervision import FRAME, RemoteHeartbeat, secondary_action, settings
from public_bridge import channel_rows


class Radio:
    """Inert PhoneAPI boundary with independent cache and saved hardware channels."""
    def __init__(self, local=10, remote=20):
        """Provide actual channel protobufs and nonzero PKI keys."""
        self.myInfo = SimpleNamespace(my_node_num=local)
        self.metadata = SimpleNamespace(firmware_version='2.7.0')
        self.isConnected = threading.Event()
        self.isConnected.set()
        self.nodesByNum = {local: {'user': {}, 'deviceMetrics': {'batteryLevel': 70}},
            remote: {'user': {'longName': 'remote', 'publicKey': base64.b64encode(b'k' * 32).decode()}}}
        self.sent = []
        self.saved = []
        for index in range(4):
            channel = channel_pb2.Channel(index=index, role=1 if index == 0 else 2 if index < 3 else 0)
            if channel.role:
                channel.settings.name = 'Main' if index == 0 else f'Mesh{index}'
                channel.settings.psk = bytes([index + 1]) * 32
            self.saved.append(channel)
        self.localNode = SimpleNamespace(channels=deepcopy(self.saved),
            writeChannel=self.write, requestChannels=self.read)

    def write(self, index):
        """Apply only the explicitly addressed channel to simulated hardware."""
        self.saved[index].CopyFrom(self.localNode.channels[index])

    def read(self):
        """Return actual saved state rather than treating a local cache mutation as proof."""
        self.localNode.channels = deepcopy(self.saved)

    def sendData(self, payload, **options):
        """Record exact destination, service port and encryption options without transmitting."""
        self.sent.append((payload, options))


class HeartbeatTests(unittest.TestCase):
    """Prove interval limits, identity checks, filtering and absence of replay bursts."""
    def setUp(self):
        """Use a local clock so test time does not alter asyncio's global clock."""
        self.now = 0
        self.radio = Radio()
        self.value = settings(dict(heartbeat=True, target=20, interval=1800))
        self.service = RemoteHeartbeat('Briar', self.value, clock=lambda: self.now, wall=lambda: 1000 + self.now)

    def packet(self, kind, nonce, **changes):
        """Build an explicitly addressed encrypted frame for this application's type."""
        packet = dict(to=10, pkiEncrypted=True, decoded=dict(portnum=256,
            payload=FRAME.pack(b'MBH1', kind, 2, nonce)))
        packet['from'] = 20
        packet.update(changes)
        return packet

    def test_disabled_minimum_and_one_request_after_long_gap(self):
        """No first-launch/catch-up burst or sub-thirty-minute periodic mode is possible."""
        for invalid in (60, 1799, True, '1800'):
            with self.assertRaises(ValueError):
                settings(dict(interval=invalid))
        self.service.tick(self.radio)
        self.assertEqual(self.radio.sent, [])
        self.now = 1799
        self.service.tick(self.radio)
        self.assertEqual(self.radio.sent, [])
        self.now = 864000
        self.service.tick(self.radio)
        self.assertEqual(len(self.radio.sent), 1)
        self.service.tick(self.radio)
        self.assertEqual(len(self.radio.sent), 1)
        payload, options = self.radio.sent[0]
        self.assertEqual(len(payload), 14)
        self.assertEqual(options['destinationId'], 20)
        self.assertEqual(options['portNum'], 256)
        self.assertTrue(options['pkiEncrypted'])
        self.assertFalse(options['wantAck'])
        self.service.configure(dict(heartbeat=False))
        self.now += 864000
        self.service.tick(self.radio)
        self.assertEqual(len(self.radio.sent), 1)

    def test_only_matching_encrypted_pong_confirms_bridge(self):
        """A routing ACK, stale nonce, other sender or plaintext cannot confirm an application."""
        self.service.tick(self.radio)
        self.now = 1800
        self.service.tick(self.radio)
        nonce = self.service.pending
        for packet in (self.packet(2, nonce + 1), self.packet(2, nonce, pkiEncrypted=False),
                self.packet(2, nonce, to=99), self.packet(2, nonce, **{'from': 99})):
            self.service.receive(packet)
        self.service.tick(self.radio)
        self.assertIsNone(self.service.last_pong)
        self.service.receive(self.packet(2, nonce))
        self.service.tick(self.radio)
        self.assertEqual(self.service.last_pong, 2800)
        self.assertEqual(len(self.radio.sent), 1)

    def test_ping_replies_rate_limited_and_pong_never_replied_to(self):
        """Repeated or distinct incoming nonces cannot amplify replies inside thirty minutes."""
        self.service.receive(self.packet(1, 99))
        self.service.tick(self.radio)
        self.assertEqual(len(self.radio.sent), 1)
        self.assertEqual(FRAME.unpack(self.radio.sent[0][0])[1], 2)
        for nonce in range(200):
            self.service.receive(self.packet(1, nonce))
        self.assertEqual(len(self.service.inbox), 64)
        self.assertGreater(self.service.dropped, 0)
        self.service.tick(self.radio)
        self.service.receive(self.packet(2, 99))
        self.service.tick(self.radio)
        self.assertEqual(len(self.radio.sent), 1)

    def test_replacement_key_and_wrong_port_do_not_reuse_old_evidence(self):
        """The local-radio/remote-key namespace is revalidated on every service handoff."""
        self.service.tick(self.radio)
        self.now = 1800
        self.service.tick(self.radio)
        nonce = self.service.pending
        self.radio.nodesByNum[20]['user']['publicKey'] = base64.b64encode(b'n' * 32).decode()
        self.service.receive(self.packet(2, nonce))
        self.service.tick(self.radio)
        self.assertIsNone(self.service.last_pong)
        self.assertEqual(len(self.radio.sent), 1)
        self.assertFalse(self.service.receive({'decoded': {'portnum': 1, 'text': 'ordinary'}}))
        self.assertTrue(self.service.receive({'decoded': {'portnum': 256, 'payload': b'bad'}}))

    def test_unknown_firmware_and_stale_pong_do_not_claim_a_live_bridge(self):
        """Unsupported PKI and delayed replies never become fresh link evidence."""
        self.radio.metadata.firmware_version = '2.4.0'
        self.service.tick(self.radio)
        self.now = 99999
        self.service.tick(self.radio)
        self.assertEqual(self.radio.sent, [])
        self.assertEqual(self.service.snapshot()['reason'], 'firmware')
        self.radio.metadata.firmware_version = '2.7.0'
        self.service.tick(self.radio)
        self.now += 1800
        self.service.tick(self.radio)
        nonce = self.service.pending
        self.now += 301
        self.service.receive(self.packet(2, nonce))
        self.service.tick(self.radio)
        self.assertIsNone(self.service.last_pong)


class ChannelTests(unittest.TestCase):
    """Verify disabled-slot semantics and refusal of stale or unrelated operations."""
    def test_delete_readback_preserves_primary_and_other_secondary_indices(self):
        """Only the confirmed secondary slot changes; it can be created again afterwards."""
        radio = Radio()
        before = [row.SerializeToString() for row in radio.saved]
        row = next(row for row in channel_rows(radio) if row['index'] == 1)
        secondary_action(radio, 'delete', 10, 1, row['fingerprint'])
        self.assertEqual(radio.saved[1].role, 0)
        self.assertEqual(radio.saved[1].index, 1)
        self.assertEqual(radio.saved[0].SerializeToString(), before[0])
        self.assertEqual(radio.saved[2].SerializeToString(), before[2])
        secondary_action(radio, 'create', 10, name='Mesh0042')
        self.assertEqual(radio.saved[1].settings.name, 'Mesh0042')
        self.assertEqual(radio.saved[2].SerializeToString(), before[2])

    def test_primary_wrong_node_stale_fingerprint_and_unconfirmed_write_are_rejected(self):
        """A cache edit or successful submission alone cannot claim successful deletion."""
        radio = Radio()
        for local, index, fingerprint in ((99, 1, 'bad'), (10, 0, 'bad'), (10, 1, 'bad')):
            with self.assertRaises(ValueError):
                secondary_action(radio, 'delete', local, index, fingerprint)
        row = next(row for row in channel_rows(radio) if row['index'] == 1)
        radio.localNode.writeChannel = lambda index: None
        with self.assertRaises(ValueError):
            secondary_action(radio, 'delete', 10, 1, row['fingerprint'])
        self.assertEqual(radio.saved[1].role, 2)


if __name__ == '__main__':
    unittest.main()
