"""Provide independent administrator radio chat over leased PhoneAPI connections."""
from __future__ import annotations

import base64
from collections import deque
import json
import secrets
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pubsub import pub

import radio_ownership as ownership
from public_bridge import channel_rows
from radio_tcp import HeartbeatMixin, RadioTCPInterface


def open_radio(selection):
    """Open the explicitly chosen transport; discovery never calls this implicitly."""
    kind, target, port = ownership.endpoint(selection)
    if kind == 'tcp':
        return RadioTCPInterface(hostname=target, portNumber=port, timeout=20)
    if kind == 'serial':
        from meshtastic.serial_interface import SerialInterface

        class ChatSerial(HeartbeatMixin, SerialInterface):
            """Use local PhoneAPI heartbeats without mesh-wide NodeInfo requests."""

        return ChatSerial(devPath=target, timeout=20)
    from radio_ble import RadioBLEInterface
    return RadioBLEInterface(address=selection.get('target') or selection.get('address'), timeout=20)


def node_key(value):
    """Normalize actual 32-byte radio public keys without guessing missing identities."""
    if isinstance(value, str):
        try:
            value = base64.b64decode(value, validate=True)
        except ValueError:
            return None
    return value if isinstance(value, bytes) and len(value) == 32 else None


def conversation_scope(interface, target):
    """Capture radio and conversation keys at event arrival, before deferred consumption."""
    scope = dict(target)
    scope.pop('fingerprint', None)
    local = getattr(getattr(interface, 'myInfo', None), 'my_node_num', None)
    nodes = getattr(interface, 'nodesByNum', {}) or {}
    own_key = node_key(nodes.get(local, {}).get('user', {}).get('publicKey'))
    scope['local_key'] = base64.b64encode(own_key).decode() if own_key else ''
    if target.get('kind') == 'dm':
        key = node_key(nodes.get(target['node'], {}).get('user', {}).get('publicKey'))
        scope['key'] = base64.b64encode(key).decode() if key else ''
    else:
        channel = next((row for row in channel_rows(interface) if row['index'] == target.get('index')), None)
        scope['key'] = channel['fingerprint'] if channel else ''
    return local, scope


class RadioChat:
    """Keep administrator history and sends separate from every forwarding queue."""

    def __init__(self):
        """Initialize a bounded encrypted RAM history without opening any transport."""
        self.interface = None
        self.selection = None
        self._lock = threading.RLock()
        self._event_lock = threading.Lock()
        self._event_cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        self._events = deque(maxlen=1000)
        self._event_bytes = 0
        self._draining = False
        self._cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        self._history = deque(maxlen=1000)
        self._seen = deque(maxlen=1000)
        self._bytes = 0
        self._last_send = {}
        self._last_heartbeat = 0
        self._retry_at, self._retry_delay = 0, 1
        self._closed = False
        self._abort = threading.Event()
        self._callback = self._receive
        pub.subscribe(self._callback, 'meshtastic.receive')

    def connect(self, selection):
        """Lease a radio already used by the bridge or own an independent radio."""
        with self._lock:
            if self._closed or self._abort.is_set():
                raise RuntimeError('Chat closed')
            if self.interface is not None and ownership.endpoint(selection) == ownership.endpoint(self.selection):
                return self.snapshot()
            self.disconnect()
            self.selection = dict(selection)
            try:
                self.interface = ownership.acquire(selection, lambda: open_radio(selection))
                if self._abort.is_set():
                    self.disconnect()
                    raise RuntimeError('Chat closed')
            except Exception:
                self._retry_at = time.monotonic() + self._retry_delay
                self._retry_delay = min(300, self._retry_delay * 2)
                raise
            self._retry_at, self._retry_delay = 0, 1
            self._last_heartbeat = 0
            return self.snapshot()

    def disconnect(self):
        """Release only the chat lease, leaving an active bridge connection intact."""
        with self._lock:
            self._drain_events()
            interface, self.interface = self.interface, None
            self.selection = None
            ownership.release(interface)

    def snapshot(self):
        """Read cached channels and nodes without reconnecting or issuing mesh traffic."""
        with self._lock:
            self._drain_events()
            interface = self.interface
            if interface is None:
                return dict(connected=False, nodes=[], channels=[], radio_id=None)
            local = int(interface.myInfo.my_node_num)
            nodes = []
            for number, row in list((interface.nodesByNum or {}).items())[:1000]:
                number = row.get('num', number)
                if type(number) is int and 0 < number < 0xffffffff and number != local:
                    user = row.get('user', {})
                    key = node_key(user.get('publicKey'))
                    nodes.append(dict(id=number, name=ownership.radio_owner_name(user) or f'!{number:08x}',
                                      key=base64.b64encode(key).decode() if key else ''))
            channels = [dict(index=row['index'], name=row['name'][:80], fingerprint=row['fingerprint'])
                        for row in channel_rows(interface)[:8]]
            event = getattr(interface, 'isConnected', None)
            connected = not getattr(interface, '_wantExit', False) and (event is None or event.is_set())
            return dict(connected=connected, radio_id=local, nodes=nodes, channels=channels)

    def poll(self):
        """Maintain the chat connection independently when forwarding is stopped."""
        with self._lock:
            if self._abort.is_set():
                return dict(connected=False, radio_id=None, nodes=[], channels=[])
            state = self.snapshot()
            if self.selection and not state['connected']:
                if time.monotonic() < self._retry_at:
                    return state
                selection = dict(self.selection)
                if self.interface is not None:
                    ownership.invalidate(self.interface)
                self.interface = None
                self.selection = None
                return self.connect(selection)
            if state['connected'] and time.monotonic() - self._last_heartbeat >= 5:
                try:
                    last_rx = getattr(self.interface, '_last_radio_rx', None)
                    if isinstance(last_rx, (int, float)) and time.monotonic() - last_rx >= 90:
                        raise ConnectionError('Radio inactive')
                    with ownership.operation(self.interface):
                        if self._abort.is_set():
                            return state
                        self.interface.sendHeartbeat()
                except Exception:
                    ownership.invalidate(self.interface)
                    self.interface = None
                    self._retry_at = time.monotonic() + 1
                    raise
                self._last_heartbeat = time.monotonic()
            return state

    def _scope(self, target):
        """Bind RAM history to current radio and conversation keys, not reused numeric IDs."""
        return conversation_scope(self.interface, target)[1]

    def _append(self, radio_id, target, text, sender, outgoing, status, token=None, scope=None):
        """Seal text and display metadata before adding it to bounded volatile history."""
        if not isinstance(text, str) or not text or len(text.encode()) > 4096:
            return
        nonce = secrets.token_bytes(12)
        data = json.dumps(dict(text=text, sender=sender, outgoing=outgoing), ensure_ascii=False).encode()
        sealed = nonce + self._cipher.encrypt(nonce, data, None)
        while self._history and (len(self._history) >= 1000 or self._bytes + len(sealed) > 1024 * 1024):
            self._bytes -= len(self._history.popleft()['sealed'])
        self._history.append(dict(radio=radio_id, target=scope or self._scope(target), sealed=sealed,
                                  status=status, token=token, created=time.time()))
        self._bytes += len(sealed)

    def history(self, target):
        """Return only the selected local-radio and conversation namespace for display."""
        with self._lock:
            if self._abort.is_set():
                return []
            local = self.snapshot()['radio_id']
            if self.interface is None:
                return []
            scope = self._scope(target)
            if 'fingerprint' in target and target['fingerprint'] != scope['key']:
                return []
            rows = []
            for row in self._history:
                if row['radio'] == local and row['target'] == scope:
                    sealed = row['sealed']
                    rows.append(dict(json.loads(self._cipher.decrypt(sealed[:12], sealed[12:], None)),
                                     status=row['status'], created=row['created']))
            return rows

    def _queue_event(self, event, interface):
        """Seal bounded SDK ingress using a lock that never surrounds radio I/O."""
        if self._closed or self._abort.is_set():
            return
        data = json.dumps(event, separators=(',', ':')).encode()
        with self._event_lock:
            if self._closed or self._abort.is_set():
                return
            nonce = secrets.token_bytes(12)
            sealed = nonce + self._event_cipher.encrypt(nonce, data, None)
            while self._events and (len(self._events) >= 1000 or self._event_bytes + len(sealed) > 1024 * 1024):
                self._event_bytes -= len(self._events.popleft()[1])
            self._events.append((interface, sealed))
            self._event_bytes += len(sealed)

    def _drain_events(self):
        """Consume sealed callbacks under the operation owner instead of the SDK publisher."""
        if self._draining or self._abort.is_set():
            return
        self._draining = True
        try:
            with self._event_lock:
                events = list(self._events)
                self._events.clear()
                self._event_bytes = 0
                cipher = self._event_cipher
            for interface, sealed in events:
                event = json.loads(cipher.decrypt(sealed[:12], sealed[12:], None))
                if event['kind'] == 'message':
                    self._receive_owned(event, interface)
                else:
                    for row in self._history:
                        if row['token'] == event['token']:
                            row['status'] = event['status']
        finally:
            self._draining = False

    def _receive(self, packet, interface=None):
        """Keep shared SDK publication independent of constructor and send operation locks."""
        if interface is None or interface is not self.interface or not isinstance(packet, dict):
            return
        decoded = packet.get('decoded')
        if not isinstance(decoded, dict):
            return
        text = decoded.get('text')
        if decoded.get('portnum') not in ('TEXT_MESSAGE_APP', 1) or not isinstance(text, str) or not text or len(text.encode()) > 4096:
            return
        sender, destination, packet_id = packet.get('from'), packet.get('to'), packet.get('id')
        if (type(sender) is not int or not 0 < sender < 0xffffffff
                or type(destination) is not int or not 0 < destination <= 0xffffffff
                or type(packet_id) is not int or not 0 <= packet_id <= 0xffffffff):
            return
        local = getattr(getattr(interface, 'myInfo', None), 'my_node_num', None)
        if type(local) is not int or not 0 < local < 0xffffffff or sender == local:
            return
        if destination == 0xffffffff:
            channel = packet.get('channel', 0)
            if type(channel) is not int or not 0 <= channel <= 7:
                return
            target = dict(kind='channel', index=channel)
        elif destination == local:
            if packet.get('pkiEncrypted') is not True:
                return
            target = dict(kind='dm', node=sender)
        else:
            return
        captured_local, scope = conversation_scope(interface, target)
        if captured_local != local:
            return
        if target['kind'] == 'channel':
            arrival_scope = packet.get('_radio_scope')
            if arrival_scope is not None and (
                    not isinstance(arrival_scope, (list, tuple))
                    or tuple(arrival_scope) != (local, target['index'], scope['key'])):
                return
            if not scope['key']:
                return
        else:
            expected = node_key(scope['key'])
            # The firmware attests to PKI decryption. Compare its sender key when available.
            if not expected or ('publicKey' in packet and node_key(packet['publicKey']) != expected):
                return
        user = (interface.nodesByNum or {}).get(sender, {}).get('user', {})
        name = ownership.radio_owner_name(user) or f'!{sender:08x}'
        self._queue_event(dict(kind='message', sender=sender, packet_id=packet_id, text=text,
                               scope=scope, radio_id=local, sender_name=name), interface)

    def _receive_owned(self, event, interface):
        """Observe this radio's text without authorizing or mutating a bridge route."""
        with self._lock:
            if self._closed or self._abort.is_set() or interface is not self.interface:
                return
            radio_id, scope = event['radio_id'], event['scope']
            identity = (radio_id, scope['local_key'], scope['kind'], scope.get('index'), scope['key'],
                        event['sender'], event['packet_id'])
            if identity in self._seen:
                return
            self._seen.append(identity)
            self._append(radio_id, scope, event['text'], event['sender_name'], False, 'received', scope=scope)

    def send(self, target, text, expected_radio, expected_key=''):
        """Send an explicit message under the selected recipient or channel identity."""
        with self._lock:
            state = self.snapshot()
            if self._closed or self._abort.is_set() or not state['connected'] or state['radio_id'] != expected_radio:
                raise ValueError('Radio changed')
            if not isinstance(text, str) or not text.strip() or len(text.encode()) > 220:
                raise ValueError('Message exceeds 220 UTF-8 bytes')
            if time.monotonic() - self._last_send.get(expected_radio, -100) < 10:
                raise ValueError('Wait 10 seconds between radio sends')
            metrics = (self.interface.nodesByNum or {}).get(expected_radio, {}).get('deviceMetrics', {})
            if metrics.get('channelUtilization', 0) >= 40:
                raise ValueError('Radio busy')
            token = secrets.token_hex(16)
            source_interface = self.interface

            def response(packet):
                """Update only this administrator operation from actual routing ACK/NAK data."""
                routing = (packet.get('decoded') or {}).get('routing') if isinstance(packet, dict) else None
                if isinstance(routing, dict):
                    status = 'acknowledged' if routing.get('errorReason', 'NONE') in ('NONE', 0) else 'rejected'
                    self._queue_event(dict(kind='ack', token=token, status=status), source_interface)

            kwargs = dict(portNum=1)
            public_scope = private_scope = None
            if target.get('kind') == 'dm':
                number = target.get('node')
                node = next((node for node in state['nodes'] if node['id'] == number), None)
                key = node_key(expected_key)
                if type(number) is not int or not node or not key or node['key'] != expected_key:
                    raise ValueError('Private recipient key changed or unavailable')
                kwargs.update(destinationId=number, pkiEncrypted=True, publicKey=key, wantAck=True,
                              onResponse=response, onResponseAckPermitted=True)
                private_scope = (expected_radio, number, key)
            elif target.get('kind') == 'channel':
                index = target.get('index')
                channel = next((row for row in state['channels'] if row['index'] == index), None)
                if (type(index) is not int or not channel
                        or target.get('fingerprint', channel['fingerprint']) != channel['fingerprint']):
                    raise ValueError('Channel unavailable')
                public_scope = ('administrator', expected_radio, index, channel['fingerprint'])
                kwargs.update(destinationId=0xffffffff, channelIndex=index, wantAck=False)
            else:
                raise ValueError('Select recipient')
            self._last_send[expected_radio] = time.monotonic()
            scope = self._scope(target)
            if target['kind'] == 'dm':
                scope['key'] = expected_key
            else:
                scope['key'] = public_scope[3]
            self._append(expected_radio, target, text, 'You', True, 'submitting', token, scope)
            try:
                with ownership.operation(self.interface):
                    if self._abort.is_set():
                        raise RuntimeError('Chat closed')
                    if getattr(self.interface, '_meshbridge_shared', False) is True:
                        packet = self.interface.send_guarded('sendData', (text.encode(),), kwargs,
                            lambda: not self._abort.is_set() and not self._closed, public_scope, private_scope)
                    else:
                        local, current = conversation_scope(self.interface, target)
                        if local != expected_radio or current != scope:
                            raise ValueError('Radio changed')
                        packet = self.interface.sendData(text.encode(), **kwargs)
            except Exception:
                for row in self._history:
                    if row['token'] == token and row['status'] == 'submitting':
                        row['status'] = 'uncertain'
                raise
            self._drain_events()
            for row in self._history:
                if row['token'] == token and row['status'] == 'submitting':
                    row['status'] = 'submitted'
            return getattr(packet, 'id', None)

    def clear(self, target=None, expected_radio=None, expected_key=''):
        """Erase one displayed conversation or rotate the complete ephemeral history key."""
        with self._lock:
            self._drain_events()
            if target is not None:
                if self.interface is None:
                    if expected_radio is not None:
                        raise ValueError('Radio changed')
                    return
                local, scope = conversation_scope(self.interface, target)
                if expected_radio is not None:
                    if local != expected_radio:
                        raise ValueError('Radio changed')
                    if target['kind'] == 'dm' and (not expected_key or expected_key != scope['key']):
                        raise ValueError('Private recipient key changed or unavailable')
                    if target['kind'] == 'channel' and (
                            not target.get('fingerprint') or target['fingerprint'] != scope['key']):
                        raise ValueError('Channel unavailable')
                if scope and 'fingerprint' in target and target['fingerprint'] != scope['key']:
                    return
                self._history = deque((row for row in self._history
                    if row['radio'] != local or row['target'] != scope), maxlen=1000)
                self._bytes = sum(len(row['sealed']) for row in self._history)
                return
            with self._event_lock:
                self._events.clear()
                self._event_bytes = 0
                self._event_cipher = AESGCM(AESGCM.generate_key(bit_length=256))
            self._history.clear()
            self._seen.clear()
            self._bytes = 0
            self._cipher = AESGCM(AESGCM.generate_key(bit_length=256))

    def close(self):
        """Drain the chat lease and erase volatile history without stopping another owner."""
        self.request_stop()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.disconnect()
            finally:
                self.clear()
                pub.unsubscribe(self._callback, 'meshtastic.receive')

    def request_stop(self):
        """Revoke pending SDK handoff permission without waiting for a blocking native call."""
        self._abort.set()
