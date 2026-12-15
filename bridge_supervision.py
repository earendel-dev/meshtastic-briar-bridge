"""Local radio configuration, passive diagnostics and bounded PKI service probes."""
from collections import OrderedDict, deque
from copy import deepcopy
import base64
import math
import re
import secrets
import struct
import time

INTERVALS = (1800, 3600, 7200, 14400, 21600, 43200, 86400)
SERVICE_PORT = 256
FRAME = struct.Struct('!4sBBQ')


def settings(value=None):
    """Validate supervision preferences without authorizing a saved route to transmit."""
    value = deepcopy(value) if isinstance(value, dict) else {}
    result = dict(watchdog=value.get('watchdog', True), heartbeat=value.get('heartbeat', False),
        interval=value.get('interval', 3600), target=value.get('target', 0),
        resume=value.get('resume', True), was_running=value.get('was_running', False),
        resume_route=value.get('resume_route', {}),
        reserve_enabled=value.get('reserve_enabled', False), active=value.get('active', 'primary'),
        primary=value.get('primary', {}), reserve=value.get('reserve', {}))
    if (any(type(result[key]) is not bool for key in ('watchdog', 'heartbeat', 'reserve_enabled', 'resume', 'was_running'))
            or type(result['interval']) is not int or result['interval'] not in INTERVALS
            or type(result['target']) is not int or not 0 <= result['target'] < 0xffffffff
            or result['active'] not in ('primary', 'reserve')):
        raise ValueError('Invalid supervision settings')
    if not isinstance(result['resume_route'], dict):
        raise ValueError('Invalid saved bridge intent')
    if result['active'] == 'reserve' and not result['reserve_enabled']:
        raise ValueError('Select the primary configuration before disabling the active reserve')
    for role in ('primary', 'reserve'):
        profile = result[role]
        if not isinstance(profile, dict):
            raise ValueError('Invalid radio profile')
        if profile:
            selection = profile.get('selection')
            if (not isinstance(selection, dict) or selection.get('kind') not in ('tcp', 'wifi', 'serial', 'ble')
                    or not isinstance(selection.get('target', selection.get('address')), str)
                    or len(selection.get('target', selection.get('address'))) > 256
                    or type(profile.get('peer', 0)) is not int or not 0 <= profile.get('peer', 0) < 0xffffffff
                    or type(profile.get('channel', -1)) is not int or not -1 <= profile.get('channel', -1) <= 7):
                raise ValueError('Invalid radio profile selection')
    return result


def key_bytes(value):
    """Normalize only real nonzero 32-byte radio public keys."""
    try:
        value = base64.b64decode(value, validate=True) if isinstance(value, str) else bytes(value)
    except (ValueError, TypeError):
        return None
    return value if len(value) == 32 and any(value) else None


def radio_snapshot(interface):
    """Read passive local-node telemetry and cached channels without transmitting RF."""
    from public_bridge import channel_rows
    from radio_ownership import radio_owner_name
    if interface is None:
        return dict(connected=False, nodes=[], channels=[], metrics={})
    connected = getattr(interface, 'isConnected', None)
    local = int(interface.myInfo.my_node_num)
    cache = interface.nodesByNum or {}
    rows = []
    for number, node in list(cache.items()):
        if not isinstance(node, dict):
            continue
        user = node.get('user') or {}
        user = user if isinstance(user, dict) else {}
        if type(number) is int and 0 < number < 0xffffffff and number != local:
            key = key_bytes(user.get('publicKey'))
            rows.append(dict(id=number, name=radio_owner_name(user) or f'!{number:08x}',
                key=base64.b64encode(key).decode() if key else ''))
    own = cache.get(local) or {}
    own = own if isinstance(own, dict) else {}
    own_user = own.get('user')
    radio_name = radio_owner_name(own_user if isinstance(own_user, dict) else {})
    device = own.get('deviceMetrics') or {}
    device = device if isinstance(device, dict) else {}
    metrics = {}
    for name in ('batteryLevel', 'voltage', 'channelUtilization', 'airUtilTx', 'uptimeSeconds'):
        value = device.get(name)
        maximum = 100 if name in ('channelUtilization', 'airUtilTx') else 255 if name == 'batteryLevel' else float('inf')
        if (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                and 0 <= value <= maximum):
            metrics[name] = value
    timestamp = own.get('lastHeard')
    if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool) and math.isfinite(timestamp) and 0 < timestamp <= time.time() + 300:
        metrics['updated_at'] = timestamp
    return dict(connected=not getattr(interface, '_wantExit', False) and bool(connected and connected.is_set()),
        radio_id=local, radio_name=radio_name, nodes=rows, channels=channel_rows(interface), metrics=metrics)


def validate_profile(state, profile, private=False, public=False):
    """Reject a replacement local node, recipient key or channel behind a saved endpoint."""
    if not state.get('connected') or state.get('radio_id') != profile.get('radio_id'):
        raise ValueError('Radio identity changed; refresh and explicitly select the configuration')
    if private:
        peer = next((row for row in state.get('nodes', ()) if row['id'] == profile.get('peer')), None)
        if not peer or not key_bytes(profile.get('peer_key')) or peer.get('key') != profile['peer_key']:
            raise ValueError('Private recipient identity changed; refresh and select again')
    if public:
        channel = next((row for row in state.get('channels', ()) if row['index'] == profile.get('channel')), None)
        if not channel or not profile.get('channel_fingerprint') or channel['fingerprint'] != profile['channel_fingerprint']:
            raise ValueError('Public channel identity changed; refresh and select again')


def secondary_action(interface, action, radio_id, index=-1, fingerprint='', name=''):
    """Mutate one confirmed secondary slot and verify actual PhoneAPI readback."""
    from public_bridge import channel_rows, create_secondary
    from meshtastic.protobuf import channel_pb2
    if int(interface.myInfo.my_node_num) != radio_id:
        raise ValueError('Radio identity changed')
    if action == 'refresh':
        return channel_rows(interface)
    if action not in ('create', 'delete'):
        raise ValueError('Unknown channel operation')
    node = interface.localNode
    before = {int(ch.index): ch.SerializeToString() for ch in node.channels}
    if action == 'delete':
        current = next((row for row in channel_rows(interface) if row['index'] == index), None)
        slot = next((ch for ch in node.channels if ch.index == index), None)
        if (type(index) is not int or index <= 0 or slot is None or slot.role != 2
                or not current or current['fingerprint'] != fingerprint):
            raise ValueError('Selected secondary channel changed')
        slot.role = channel_pb2.Channel.Role.DISABLED
        slot.ClearField('settings')
        node.writeChannel(index)
    else:
        index = create_secondary(interface, name)
    # No deleteChannel(): it shifts unrelated slots in the official SDK.
    node.requestChannels()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        channels = list(node.channels or ())
        if len(channels) >= len(before):
            slot = next((ch for ch in channels if ch.index == index), None)
            if slot is not None:
                expected = slot.role == 0 if action == 'delete' else slot.role == 2 and slot.settings.name == name.strip()
                unchanged = all(ch.SerializeToString() == before[ch.index]
                    for ch in channels if ch.index != index and ch.index in before)
                if expected and unchanged:
                    return channel_rows(interface)
                raise ValueError('Channel readback does not match the requested operation')
        time.sleep(.05)
    raise TimeoutError('Channel write outcome is unconfirmed; refresh before retrying')


def radio_setup(interface, action='refresh', radio_id=0, index=-1, fingerprint='', name=''):
    """Use a shared owner's serialized configuration command when it owns the real SDK."""
    if action != 'refresh':
        if getattr(interface, '_meshbridge_shared', False) is True:
            interface.configure_secondary(action, radio_id, index, fingerprint, name)
        else:
            secondary_action(interface, action, radio_id, index, fingerprint, name)
    return radio_snapshot(interface)


class RemoteHeartbeat:
    """Exchange 14-byte application probes; never retry user messages or manage peers."""

    def __init__(self, network, value=None, clock=time.monotonic, wall=time.time):
        """Own one active-radio namespace and a bounded service-only ingress queue."""
        self.network = 1 if network == 'Bitchat' else 2
        self.clock, self.wall = clock, wall
        self.value = settings(value)
        self.inbox = deque(maxlen=64)
        self.last_sent = None
        self.pending = None
        self.scope = None
        self.last_pong = None
        self.last_pong_at = None
        self.pending_at = None
        self.reason = 'disabled' if not self.value['heartbeat'] else 'disconnected'
        self.responded = OrderedDict()
        self.seen_requests = OrderedDict()
        self.requests = self.responses = self.dropped = 0

    def configure(self, value):
        """Revoke queued probes immediately when settings or endpoint intent changes."""
        value = settings(value)
        if any(value[key] != self.value[key] for key in ('heartbeat', 'target', 'interval')):
            self.pending = self.scope = self.last_pong = self.last_sent = None
            self.last_pong_at = self.pending_at = None
            self.inbox.clear()
        self.value = value

    def receive(self, packet):
        """Bound opaque service ingress on the protocol owner, outside SDK callbacks."""
        decoded = packet.get('decoded', {}) if isinstance(packet, dict) else {}
        if decoded.get('portnum') not in (SERVICE_PORT, 'PRIVATE_APP'):
            return False
        if self.value['heartbeat']:
            if len(self.inbox) == self.inbox.maxlen:
                self.dropped += 1
            else:
                self.inbox.append(packet)
        return True

    def snapshot(self):
        """Expose probe evidence separately from local health or user delivery ACKs."""
        return dict(enabled=self.value['heartbeat'], target=self.value['target'],
            last_pong=self.last_pong, requests=self.requests, responses=self.responses,
            last_pong_age=max(0, self.clock() - self.last_pong_at) if self.last_pong_at is not None else None,
            reason=self.reason, dropped=self.dropped, payload_bytes=FRAME.size)

    def tick(self, interface):
        """Send at most one due PING and one rate-limited PONG under an SDK owner lock."""
        value = self.value
        if not value['heartbeat']:
            self.reason = 'disabled'
            self.inbox.clear()
            return
        if interface is None:
            self.reason = 'disconnected'
            self.inbox.clear()
            return
        state = radio_snapshot(interface)
        if not state['connected']:
            self.reason = 'disconnected'
            self.inbox.clear()
            return
        version = getattr(getattr(interface, 'metadata', None), 'firmware_version', '')
        match = re.match(r'^(\d+)\.(\d+)', version) if isinstance(version, str) else None
        if not match or tuple(map(int, match.groups())) < (2, 5):
            self.reason = 'firmware'
            self.inbox.clear()
            return
        target = next((row for row in state['nodes'] if row['id'] == value['target']), None)
        key = key_bytes(target['key']) if target else None
        if not state['connected'] or not key or state['radio_id'] == value['target']:
            self.reason = 'target'
            self.inbox.clear()
            return
        self.reason = 'waiting'
        scope = (state['radio_id'], value['target'], key)
        now = self.clock()
        if self.scope != scope:
            self.scope, self.pending, self.last_pong = scope, None, None
            self.last_pong_at = self.pending_at = None
            self.last_sent = now  # Do not burst on startup, recovery or reserve activation.

        def send(kind, nonce):
            """Recheck authorization and PKI identity at the shared physical handoff."""
            guard = lambda: self.value is value and self.scope == scope and self.value['heartbeat']
            options = dict(destinationId=scope[1], portNum=SERVICE_PORT, wantAck=False,
                wantResponse=False, pkiEncrypted=True, publicKey=key)
            payload = FRAME.pack(b'MBH1', kind, self.network, nonce)
            if getattr(interface, '_meshbridge_shared', False) is True:
                interface.send_guarded('sendData', (payload,), options, guard, private_scope=scope)
            elif guard():
                interface.sendData(payload, **options)

        for unused in range(min(len(self.inbox), 64)):
            packet = self.inbox.popleft()
            payload = packet.get('decoded', {}).get('payload')
            if (packet.get('from') != scope[1] or packet.get('to') != scope[0]
                    or packet.get('pkiEncrypted') is not True
                    or not isinstance(payload, bytes) or len(payload) != FRAME.size):
                continue
            magic, kind, network, nonce = FRAME.unpack(payload)
            if magic != b'MBH1' or network != self.network or kind not in (1, 2):
                continue
            if kind == 2 and self.pending == nonce and self.pending_at is not None and 0 <= now - self.pending_at <= 300:
                self.last_pong, self.last_pong_at, self.pending = self.wall(), now, None
            elif kind == 1 and (scope, nonce) not in self.seen_requests:
                self.seen_requests[(scope, nonce)] = None
                while len(self.seen_requests) > 256:
                    self.seen_requests.popitem(last=False)
                if now - self.responded.get(scope, -1e20) < 1800:
                    continue
                self.responded[scope] = now
                while len(self.responded) > 256:
                    self.responded.popitem(last=False)
                send(2, nonce)
                self.responses += 1
        if self.last_sent is None or now - self.last_sent >= value['interval']:
            self.last_sent = now  # Never catch up missed probes or increase retries after failure.
            self.pending = secrets.randbits(64)
            self.pending_at = now
            send(1, self.pending)
            self.requests += 1
