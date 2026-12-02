"""Provide explicit Meshtastic discovery, one transport owner and identity-bound private sends."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import threading
import time

from pubsub import pub

from radio_stats import RadioStats
from radio_tcp import HeartbeatMixin, RadioTCPInterface


async def owned_call(function, *args):
    """Wait for a blocking SDK call to finish even when its async caller is cancelled."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise


async def search_wifi(excluded=(), on_found=None):
    """List verified Meshtastic identities rather than arbitrary services with an open port."""
    from radio_search import search
    from radio_ownership import active_selections, merge_selections
    active = [dict(row, kind='wifi', address=row['target'])
              for row in active_selections() if row['kind'] == 'tcp']
    rows = await search(set(excluded) | {row['address'] for row in active}, on_found)
    return merge_selections(active, rows)


async def search_ble(on_found=None):
    """Publish nearby candidates immediately without pairing or claiming a radio."""
    from radio_ble_discovery import scan
    from radio_ownership import active_selections, merge_selections
    active = [dict(row, address=row['target']) for row in active_selections() if row['kind'] == 'ble']
    return merge_selections(active, await scan(on_found=on_found))


def search_serial():
    """Enumerate serial candidates without opening or pairing their transports."""
    from serial.tools.list_ports import comports
    return [dict(kind='serial', address=row.device, label=f'{row.device} — {row.description}') for row in comports()]


def public_key(value):
    """Normalize a node's actual advertised public key for identity comparisons."""
    if isinstance(value, bytes):
        return base64.b64encode(value).decode('ascii') if len(value) == 32 else ''
    if isinstance(value, str):
        try:
            decoded = base64.b64decode(value, validate=True)
            return base64.b64encode(decoded).decode('ascii') if len(decoded) == 32 else ''
        except ValueError:
            pass
    return ''


class RadioClient:
    """Keep one SDK transport, ignore unrelated pubsub traffic and count actual ACKs."""

    def __init__(self, received):
        """Install one retained pubsub callback and a caller-owned packet dispatcher."""
        self.received = received
        self.interface = None
        self.stats = RadioStats()
        self._lock = threading.RLock()
        self._callback = self._receive
        pub.subscribe(self._callback, 'meshtastic.receive')
        self.selection = None

    def connect(self, selection):
        """Replace the selected transport after the preceding SDK owner has closed."""
        with self._lock:
            self.close_transport()
            from radio_ownership import acquire
            self.interface = acquire(selection, lambda: self._open_interface(selection))
            self.selection = dict(selection)
            return self.snapshot()

    def _open_interface(self, selection):
        """Create a transport only when the shared connection registry has no owner."""
        with self._lock:
            kind = selection['kind']
            address = selection.get('target') or selection['address']
            if kind in ('wifi', 'tcp'):
                interface = RadioTCPInterface(hostname=address, portNumber=selection.get('port', 4403), timeout=20)
            elif kind == 'serial':
                from meshtastic.serial_interface import SerialInterface

                class PrivateSerialInterface(HeartbeatMixin, SerialInterface):
                    """Use local-only nonce heartbeats on the SDK serial transport."""

                interface = PrivateSerialInterface(devPath=address, timeout=20)
            elif kind == 'ble':
                from radio_ble import RadioBLEInterface
                interface = RadioBLEInterface(address=address, timeout=20)
            else:
                raise ValueError('Unsupported radio transport')
            return interface

    def snapshot(self):
        """Read passive SDK cache and actual ACK/packet counters without another connection."""
        from bridge_supervision import radio_snapshot
        with self._lock:
            try:
                result = radio_snapshot(self.interface)
            except (ConnectionError, OSError, EOFError):
                result = radio_snapshot(None)
            result['statistics'] = self.stats.snapshot()
            metrics = result['metrics']
            for source, target in (('channelUtilization', 'channel_utilization_percent'), ('airUtilTx', 'tx_airtime_percent')):
                if source in metrics:
                    result['statistics'][target] = metrics[source]
            return result

    def heartbeat(self):
        """Send only local PhoneAPI liveness traffic, excluding mesh-wide NodeInfo requests."""
        with self._lock:
            if self.interface is not None:
                self.interface.sendHeartbeat()

    def send_private(self, radio_id, peer_id, peer_key, text, on_result=None):
        """Serialize radio mutations shared with the independent administrator card."""
        from radio_ownership import operation
        with self._lock:
            with operation(self.interface):
                return self._send_private_owned(radio_id, peer_id, peer_key, text, on_result)

    def _send_private_owned(self, radio_id, peer_id, peer_key, text, on_result=None):
        """Refuse missing/changed PKI keys and submit one bounded private radio packet."""
        if type(peer_id) is not int or not 0 < peer_id < 0xffffffff or peer_id == radio_id:
            raise ValueError('A private radio recipient is required')
        payload = text.encode('utf-8')
        if not payload or len(payload) > 220:
            raise ValueError('Radio text exceeds 220 UTF-8 bytes')
        with self._lock:
            state = self.snapshot()
            actual = next((row for row in state['nodes'] if row['id'] == peer_id), None)
            if (not state['connected'] or state['radio_id'] != radio_id or actual is None
                    or not peer_key or actual['key'] != peer_key):
                raise ValueError('Radio identity changed or PKI key is unavailable')
            token = self.stats.begin(True)
            started = time.monotonic()

            def response(packet):
                """Record one native routing ACK without retaining message content."""
                self.stats.response(token, packet)
                if on_result is not None:
                    on_result(packet)

            try:
                guard = getattr(self, 'private_guard', lambda: True)
                options = dict(destinationId=peer_id, portNum=1,
                    wantAck=True, onResponse=response, onResponseAckPermitted=True,
                    pkiEncrypted=True, publicKey=base64.b64decode(peer_key))
                if getattr(self.interface, '_meshbridge_shared', False) is True:
                    packet = self.interface.send_guarded('sendData', (payload,), options, guard,
                        private_scope=(radio_id, peer_id, base64.b64decode(peer_key)))
                else:
                    if not guard():
                        raise ConnectionError('Private radio route revoked')
                    packet = self.interface.sendData(payload, **options)
                self.stats.accepted(token, time.monotonic() - started)
                return packet.id
            except Exception:
                self.stats.rejected(token)
                raise

    def _receive(self, packet, interface=None):
        """Dispatch only this owner's decoded text; control packets never reach the bridge."""
        if interface is not self.interface or not isinstance(packet, dict):
            return
        self.stats.observe(packet)
        decoded = packet.get('decoded', {})
        if decoded.get('portnum') in ('PRIVATE_APP', 256):
            self.received(dict(packet))
            return
        if decoded.get('portnum') not in ('TEXT_MESSAGE_APP', 1):
            return
        from message_attribution import mesh_text
        text = mesh_text(packet)
        if text:
            self.received(dict(packet, decoded=dict(decoded, text=text)))

    def close_transport(self, failed=False):
        """Close only the SDK session owned by this client."""
        with self._lock:
            previous, self.interface = self.interface, None
            if previous is not None:
                from radio_ownership import release, invalidate
                (invalidate if failed else release)(previous)

    def close(self):
        """Release the pubsub subscription after the selected transport closes."""
        self.close_transport()
        pub.unsubscribe(self._callback, 'meshtastic.receive')


    def send_public(self, scope, text, guard):
        """Submit one bounded broadcast after checking mode and channel identity at handoff."""
        from radio_ownership import operation
        from public_bridge import public_radio_payload
        with self._lock, operation(self.interface):
            state = self.snapshot()
            channel = next((row for row in state.get('channels', ()) if row['index'] == scope[2]), None)
            if (not guard() or not state['connected'] or state.get('radio_id') != scope[1]
                    or not channel or channel['fingerprint'] != scope[3]):
                raise ValueError('Public route changed before handoff')
            options = dict(destinationId=0xffffffff, channelIndex=scope[2], portNum=1, wantAck=False)
            if getattr(self.interface, '_meshbridge_shared', False) is True:
                return self.interface.send_guarded('sendData', (text.encode(),), options, guard, scope, relay_frame=True)
            return self.interface.sendData(public_radio_payload(text), **options)

    def setup(self, action='refresh', radio_id=0, index=-1, fingerprint='', name=''):
        """Read this endpoint or mutate one explicitly confirmed secondary channel."""
        from radio_ownership import operation
        from bridge_supervision import radio_setup
        with self._lock, operation(self.interface):
            if self.interface is None:
                raise ConnectionError('Radio unavailable')
            return radio_setup(self.interface, action, radio_id, index, fingerprint, name)

    def supervise(self, supervisor):
        """Send service probes only under this radio's serialized operation owner."""
        from radio_ownership import operation
        with self._lock, operation(self.interface):
            supervisor.tick(self.interface)

    def create_channel(self, name):
        """Create only an explicitly requested unused secondary channel on the existing owner."""
        from radio_ownership import operation
        from public_bridge import create_secondary
        with self._lock, operation(self.interface):
            if self.interface is None:
                raise ConnectionError('Radio unavailable')
            if hasattr(self.interface, 'create_secondary'):
                self.interface.create_secondary(name)
            else:
                create_secondary(self.interface, name)
            return self.snapshot()['channels']
