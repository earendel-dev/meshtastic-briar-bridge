"""Independent, bounded public text routes; never admit direct/private packets."""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass, replace
import hashlib
import re
import time
from pathlib import Path
import contextlib
from message_attribution import forwarded_message, mesh_text


async def sdk_call(function, *args):
    """Wait for a started native mutation to settle before cancellation releases its owner."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise

BROADCAST = 0xffffffff
MAX_QUEUE = 200
MAX_SEEN = 4096
MAX_TEXT = 32768
# Meshtastic's public simple keys share the first 15 bytes of the expanded preset.
_PUBLIC_PSK_PREFIX = bytes.fromhex('d4f1bb3a20290759f0bcffabcf4e69')
# A portable origin survives both native forum synchronization and BLE rebroadcast.
# It is provenance supplied by a gateway, not an authentication claim about the author.
MARKER = re.compile(r'^\[MB1:([0-9a-f]{24}):([0-9]{1,3})/([0-9]{1,3})\] ')
LEGACY_WIRE_LABELS = ('[Bitchat] ', '[Briar] ', '[Mesh] ')


def _escape_wire_body(text):
    """Distinguish a literal leading legacy label from an old bridge wrapper."""
    return ' ' + text if text.lstrip(' ').startswith(LEGACY_WIRE_LABELS) else text


def radio_text(text):
    """Remove the internal envelope while preserving the chosen visible presentation."""
    marker = MARKER.match(text)
    if marker:
        body = text[marker.end():]
        for label in LEGACY_WIRE_LABELS:
            if body.startswith(label):
                return body[len(label):]
        if body.startswith(' ') and body.lstrip(' ').startswith(LEGACY_WIRE_LABELS):
            return body[1:]
        return body
    return text


def public_radio_payload(frame):
    """Keep the origin envelope inside the bridge and encode only the radio message."""
    if not MARKER.match(frame) or len(frame.encode('utf-8')) > 220:
        raise ValueError('Invalid public bridge frame')
    payload = radio_text(frame).encode('utf-8')
    if not payload:
        raise ValueError('Empty public bridge message')
    return payload


@dataclass(frozen=True)
class PublicSettings:
    enabled: bool = False
    source: str = ''
    channel: int = -1
    direction: str = 'both'
    mode: str = 'automatic'
    interval: int = 60
    show_tag: bool = False
    show_nickname: bool = True
    channel_consent: str = ''

    @classmethod
    def read(cls, value):
        """Validate versioned public settings and preserve public-off defaults."""
        value = value if isinstance(value, dict) else {}
        result = cls(**{key: value.get(key, field.default) for key, field in cls.__dataclass_fields__.items()})
        if (type(result.enabled) is not bool or type(result.show_tag) is not bool
                or type(result.show_nickname) is not bool or not isinstance(result.source, str)
                or len(result.source) > 256 or type(result.channel) is not int
                or not isinstance(result.channel_consent, str)
                or (result.channel_consent and not re.fullmatch('[0-9a-f]{64}', result.channel_consent))
                or not -1 <= result.channel <= 7 or result.direction not in ('both', 'radio', 'chat')
                or result.mode not in ('automatic', 'interval', 'once')
                or type(result.interval) is not int or not 5 <= result.interval <= 86400):
            raise ValueError('Invalid public bridge settings')
        return result


class PublicChannelConsentRequired(ValueError):
    """An open channel may start only with explicit consent for its current audience."""


def public_channel_consent(settings, state):
    """Return the required approval for the exact public source and radio channel."""
    if not settings.get('enabled'):
        return ''
    channel = next((row for row in state.get('channels', ())
                    if row['index'] == settings.get('channel')), None)
    if not channel or channel.get('shared_secret') is not False:
        return ''
    identity = (settings['source'], state.get('radio_id'), channel['index'], channel['fingerprint'])
    return hashlib.sha256(repr(identity).encode('utf-8')).hexdigest()


def mesh_author(value):
    """Normalize radio-origin sender IDs without treating a display name as identity."""
    if type(value) is int and 0 < value < BROADCAST:
        return f'!{value:08x}'
    return ''


def normalize_radio_blocks(values):
    """Accept only bounded, canonical Meshtastic node identifiers."""
    if (not isinstance(values, (tuple, list)) or len(values) > MAX_SEEN
            or any(not isinstance(value, str) or not re.fullmatch(r'![0-9a-f]{8}', value)
                   or not mesh_author(int(value[1:], 16)) for value in values)):
        raise ValueError('Invalid Meshtastic forwarding blocklist')
    return sorted(set(values))


def channel_rows(interface):
    """Read configured channels, without exposing PSKs to the view or log."""
    channels = [ch for ch in (getattr(getattr(interface, 'localNode', None), 'channels', ()) or ())
                if ch.role in (1, 2) and 0 <= ch.index <= 7
                and callable(getattr(ch.settings, 'SerializeToString', None))]
    primary = next((ch.settings.psk for ch in channels if ch.role == 1), b'')
    rows = []
    for ch in channels:
        key = ch.settings.psk
        identity = ch.settings.SerializeToString()
        if ch.role == 2 and not key:
            key = primary
            identity = b'inherited-key\0' + hashlib.sha256(key).digest() + identity
        protected = len(key) == 32 or (len(key) == 16 and key[:15] != _PUBLIC_PSK_PREFIX)
        rows.append(dict(index=int(ch.index), name=ch.settings.name or ('Primary' if ch.role == 1 else 'Channel'),
                         fingerprint=hashlib.sha256(identity).hexdigest(), shared_secret=protected))
    return rows


def create_secondary(interface, name):
    """Explicitly create one unused secondary slot; leave primary/radio settings alone."""
    if not isinstance(name, str) or not name.strip() or len(name.strip().encode()) > 11:
        raise ValueError('Channel name must contain 1–11 UTF-8 bytes')
    from meshtastic.protobuf import channel_pb2
    import secrets
    channels = interface.localNode.channels
    slot = next((ch for ch in channels if ch.index > 0 and ch.role == 0), None)
    if slot is None:
        raise ValueError('No unused secondary channel slot')
    before = channel_pb2.Channel()
    before.CopyFrom(slot)
    try:
        slot.role = channel_pb2.Channel.Role.SECONDARY
        slot.settings.name = name.strip()
        slot.settings.psk = secrets.token_bytes(32)
        interface.localNode.writeChannel(slot.index)
    except BaseException:
        slot.CopyFrom(before)
        raise
    return int(slot.index)


def origin_id(network, source, author, message_id):
    """Bind a stable origin to the network, source, author and native message ID."""
    return hashlib.sha256('\0'.join((network, source, author, str(message_id))).encode()).hexdigest()[:24]


def split_text(text, token, *, label=''):
    """Keep every Unicode code point and fit the final envelope in 220 bytes."""
    if not text or len(text.encode()) > MAX_TEXT + 256:
        raise ValueError('Public message exceeds the text limit')
    parts, part, size = [], [], 0
    # Reserve the worst-case 3-digit part/count envelope (40 bytes).
    budget = 220 - len(f'[MB1:{token}:999/999] {label}'.encode()) - (not label)
    for char in text:
        width = len(char.encode())
        if size + width > budget:
            parts.append(''.join(part)); part, size = [], 0
        part.append(char); size += width
    parts.append(''.join(part))
    if len(parts) > 200:
        raise ValueError('Public message has too many parts')
    if not label:
        parts = [_escape_wire_body(body) for body in parts]
    return [f'[MB1:{token}:{i}/{len(parts)}] {label}{body}' for i, body in enumerate(parts, 1)]


class PublicBridge:
    """One route owns its queues, batch boundaries, cursor and cancellation generation."""

    def __init__(self, network, send_radio, send_chat, state, log=lambda *args: None,
                 blocked=lambda author: False, seal=lambda text: text, unseal=lambda text: text):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        self.network, self.send_radio, self.send_chat, self.state = network, send_radio, send_chat, state
        self.log, self.blocked, self.seal, self.unseal = log, blocked, seal, unseal
        self.settings = PublicSettings()
        self.active = False
        self.scope = None
        self.epoch = 0
        self.queues = {}
        self.seen = OrderedDict()
        self.last_flush = self.last_radio = 0.0
        self.batch = None
        self.lock = asyncio.Lock()
        self.storage = None
        self.storage_profile = None
        self._seen_dirty = False
        self.retain_queue = False
        self.overflows = 0
        self.notices = deque(maxlen=MAX_QUEUE)
        self._handoff = None

    def open_storage(self, path, profile, retain_queue=False):
        """Restore opaque IDs and optionally exact protected, bounded pending route scopes."""
        from public_queue_store import load
        self.storage, self.storage_profile = Path(path), profile
        self.retain_queue = bool(retain_queue)
        if self.storage.exists():
            self.seen, self.queues = load(self.storage, profile, self.network, self.seal, self.retain_queue)

    def _save_seen(self):
        """Commit admission, uncertainty or completion before another external handoff."""
        if self.storage and self._seen_dirty:
            from public_queue_store import save
            save(self.storage, self.storage_profile, self.network, self.seen,
                 self.queues, self.unseal, self.retain_queue)
            self._seen_dirty = False

    def _queued_bytes(self):
        """Bound retained text independently from packet count and incoming peer count."""
        return sum(len(self.unseal(row['text']).encode()) for queue in self.queues.values() for row in queue)

    def stop(self):
        """Revoke pending route authorization without resetting another mode."""
        self.active = False
        self.epoch += 1
        self.batch = None

    async def configure(self, settings, *, history=()):
        """Validate channel identity and baseline history before enabling this public route."""
        settings = PublicSettings.read(settings)
        if self.active and settings != self.settings and replace(self.settings, show_tag=settings.show_tag,
                show_nickname=settings.show_nickname) == settings:
            self.settings = settings
            return
        self.stop()
        epoch = self.epoch
        if not settings.enabled:
            self.settings = settings
            return
        state = await self.state()
        channel = next((c for c in state.get('channels', ()) if c['index'] == settings.channel), None)
        if (not state.get('connected') or not channel or not settings.source
                or not isinstance(state.get('radio_id'), int)):
            raise ValueError('Public source or Meshtastic channel unavailable')
        if epoch != self.epoch:
            return
        consent = public_channel_consent(asdict(settings), state)
        if consent and settings.channel_consent != consent:
            raise PublicChannelConsentRequired('Confirm forwarding on this open or factory-key channel.')
        self.retire_blocked()
        self.scope = (settings.source, state['radio_id'], settings.channel, channel['fingerprint'])
        if self.scope not in self.queues:
            if len(self.queues) >= 16:
                empty = next((key for key, queue in self.queues.items() if not queue), None)
                if empty is None:
                    raise OverflowError('Public route capacity exhausted')
                del self.queues[empty]
            self.queues[self.scope] = deque()
        self.settings = settings
        self.last_flush = time.monotonic()
        # Baseline old forum posts, including delayed posts with earlier timestamps.
        for row in history:
            self.remember(origin_id(self.network, settings.source, row.get('authorId', ''), row['id']))
        self.active = True
        self.log('Public', 'started', settings.source, settings.channel)

    def remember(self, identity):
        """Retain a bounded opaque duplicate identity independently of message text."""
        if identity in self.seen:
            return False
        self.seen[identity] = None
        self._seen_dirty = True
        while len(self.seen) > MAX_SEEN:
            self.seen.popitem(last=False)
        return True

    def chat(self, message_id, author, name, text, *, source, local=False):
        """Admit only new nonlocal text from the selected public source."""
        if (not self.active or source != self.settings.source or local or not isinstance(text, str) or not text.strip()
                or self.blocked(author) or self.settings.direction not in ('both', 'radio')):
            return False

        # Gateway-origin posts never become new RF submissions, even in another instance.
        if MARKER.match(text):
            self.log('Public', 'gateway_origin', source, self.settings.channel)
            return False
        identity = origin_id(self.network, source, author, message_id)
        if identity in self.seen:
            return False
        size = len(text.encode('utf-8'))
        if size > MAX_TEXT:
            self.remember(identity)
            self._record_notice('oversize', 'radio', size)
            self._save_seen()
            self.log('Public', 'message_too_large', source, self.settings.channel)
            return False
        if self.network in ('Bitchat', 'Briar'):
            display = forwarded_message(text, self.network, name, self.settings)
            frames = split_text(display, identity)
        else:
            name = ' '.join(str(name).split())[:24]
            frames = split_text(f'[{self.network}] {name}: {text}', identity)
        queue = self.queues[self.scope]
        from public_queue_store import MAX_BYTES
        if (sum(map(len, self.queues.values())) + len(frames) > MAX_QUEUE
                or self._queued_bytes() + sum(len(frame.encode()) for frame in frames) > MAX_BYTES):
            self.overflows += 1
            self.log('Public', 'queue_full', source, self.settings.channel)
            return False
        self.remember(identity)
        for index, frame in enumerate(frames):
            queue.append(dict(id=f'{identity}:{index + 1}', direction='radio', text=self.seal(frame), author=author))
        self._save_seen()
        return True

    def radio(self, packet, sender=''):
        """Admit only selected-channel broadcasts and preserve portable origin attribution."""
        if (not self.active or self.settings.direction not in ('both', 'chat')
                or packet.get('to') != BROADCAST or packet.get('channel', 0) != self.settings.channel
                or packet.get('pkiEncrypted') is True
                or (packet.get('from') == self.scope[1] and not packet.get('_shared_public'))
                or not packet.get('id')):
            return False
        author = mesh_author(packet.get('from'))
        if not author or self.blocked(author):
            return False
        expected = self.scope[1:]
        received = packet.get('_radio_scope')
        if received is not None and (
                not isinstance(received, (list, tuple)) or tuple(received) != expected):
            return False
        text = mesh_text(packet)
        if not text:
            return False
        marker = MARKER.match(text)
        if marker and marker[1] in self.seen:
            return False
        portable = marker[1] if marker else origin_id(
            'Mesh', str(self.settings.channel), str(packet['from']), packet['id'])
        # A shared-owner or legacy marker stays stable for each forwarded part.
        # The local receipt includes the selected radio and channel key so another channel cannot
        # consume it through a reused packet number or overlapping marker.
        identity = origin_id('MeshReceive', str(expected), portable, marker[2] if marker else '1')
        if identity in self.seen:
            return False
        size = len(text.encode('utf-8'))
        if size > MAX_TEXT:
            self.remember(identity)
            self._record_notice('oversize', 'chat', size)
            self._save_seen()
            self.log('Public', 'message_too_large', self.settings.source, self.settings.channel)
            return False
        queue = self.queues[self.scope]
        from public_queue_store import MAX_BYTES
        if sum(map(len, self.queues.values())) >= MAX_QUEUE or self._queued_bytes() + len(text.encode()) + 128 > MAX_BYTES:
            self.overflows += 1
            self.log('Public', 'queue_full', self.settings.source, self.settings.channel)
            return False
        self.remember(identity)
        if not marker:
            limit = 255 if self.network == 'Bitchat' and self.settings.source.startswith('tor:') else None
            display = forwarded_message(text, 'Meshtastic', sender or str(packet['from']), self.settings, limit=limit)
            text = f'[MB1:{portable}:1/1] {_escape_wire_body(display)}'
        queue.append(dict(id=identity, direction='chat', text=self.seal(text), author=author))
        self._save_seen()
        return True

    @staticmethod
    def _operation_id(scope, row):
        """Derive an opaque review and handoff reference bound to the original route."""
        return hashlib.sha256((str(scope) + row['id']).encode()).hexdigest()[:48]

    def _record_notice(self, status, direction, size):
        """Keep bounded, content-free evidence of declined and retired messages."""
        self.notices.appendleft(dict(state=status, direction=direction, size=size))

    def retire_blocked(self):
        """Permanently retire work admitted before a block, even on frozen routes."""
        for queue in self.queues.values():
            for row in list(queue):
                if not row.get('revoked') and not self.blocked(row['author']):
                    continue
                if row is self._handoff:
                    if not row.get('revoked'):
                        row['revoked'] = True
                        self._seen_dirty = True
                    continue
                queue.remove(row)
                self._seen_dirty = True
                status = 'blocked_uncertain' if row.get('state') == 'uncertain' else 'blocked'
                self._record_notice(status, row['direction'], len(self.unseal(row['text']).encode()))
                if self.batch is not None:
                    self.batch.discard(row['id'])
        self._save_seen()

    def review(self):
        """Return bounded on-demand previews; exclude routing secrets and diagnostic logs."""
        rows = []
        for scope, queue in self.queues.items():
            for row in queue:
                text = self.unseal(row['text'])
                in_flight = row is self._handoff
                status = 'sending' if in_flight else row.get('state', 'queued')
                rows.append(dict(reference=self._operation_id(scope, row), state=status,
                    direction=row['direction'], size=len(text.encode()), preview=radio_text(text)[:160],
                    retry=status == 'uncertain' and self._retry_allowed(scope, row),
                    discard=not in_flight, current=scope == self.scope))
        return rows + list(self.notices)

    def _retry_allowed(self, scope, row):
        """Allow explicit retries only under the original currently authorized route."""
        return (self.active and scope == self.scope and not row.get('revoked')
                and self.settings.direction in ('both', row['direction']) and not self.blocked(row['author']))

    def queue_action(self, reference, action):
        """Change an exact reviewed item, persisting the decision before another handoff."""
        if action not in ('retry', 'discard'):
            raise ValueError('Unsupported public queue action')
        for scope, queue in self.queues.items():
            for index, row in enumerate(queue):
                if self._operation_id(scope, row) != reference:
                    continue
                if row is self._handoff:
                    raise ValueError('Public item is already being submitted')
                if action == 'retry':
                    if row.get('state') != 'uncertain' or not self._retry_allowed(scope, row):
                        raise ValueError('This public item cannot be retried on the current route')
                    row['state'] = 'queued'
                else:
                    del queue[index]
                self._seen_dirty = True
                try:
                    self._save_seen()
                except Exception:
                    if action == 'retry':
                        row['state'] = 'uncertain'
                    else:
                        queue.insert(index, row)
                    raise
                if self.batch is not None:
                    self.batch.discard(row['id'])
                return self.review()
        raise ValueError('Public queue item is no longer available')

    def snapshot(self):
        """Expose aggregate bounded queue state without retaining text in diagnostics."""
        rows = [row for queue in self.queues.values() for row in queue]
        return dict(queued=sum(row.get('state', 'queued') == 'queued' for row in rows),
            uncertain=sum(row.get('state') == 'uncertain' for row in rows),
            overflows=self.overflows, capacity=MAX_QUEUE, active=self.active,
            waiting_once=self.active and self.settings.mode == 'once' and self.batch is None)

    def synchronize_once(self):
        """Capture both public forwarding legs at one explicit button boundary."""
        if not self.active:
            raise ValueError('Public bridge stopped')
        self.batch = {row['id'] for row in self.queues[self.scope]}

    async def tick(self, private_pending=False):
        """Drain only currently authorized public work under independent timing and route identity."""
        if self.lock.locked() or not self.active:
            return
        async with self.lock:
            scope, epoch, settings = self.scope, self.epoch, self.settings
            self.retire_blocked()
            state = await self.state()
            if not self.active or epoch != self.epoch:
                return
            channel = next((c for c in state.get('channels', ()) if c['index'] == settings.channel), None)
            if not state.get('connected'):
                return
            if state.get('radio_id') != scope[1] or not channel or channel['fingerprint'] != scope[3]:
                self.stop()
                self.log('Public', 'route_changed', settings.source, settings.channel)
                return
            queue = self.queues[scope]
            self._save_seen()
            allowed = lambda row: (row.get('state', 'queued') == 'queued' and settings.direction in ('both', row['direction'])
                and not row.get('revoked') and not self.blocked(row['author']))
            # Direction uses chat/radio; never relabel old work when policy changes.
            pending = {row['id'] for row in queue if allowed(row)}
            if self.batch is not None:
                self.batch.intersection_update(pending)
                if not self.batch:
                    self.batch = None
                    self.last_flush = time.monotonic()
                    return
            if settings.mode == 'once' and self.batch is None:
                return
            if settings.mode == 'interval' and self.batch is None:
                if time.monotonic() - self.last_flush < settings.interval:
                    return
                self.batch = pending
            sent_chat = 0
            for row in list(queue):
                if not self.active or self.epoch != epoch:
                    return
                if not allowed(row) or (self.batch is not None and row['id'] not in self.batch):
                    continue
                def guard(item=row):
                    """Keep final handoff bound to the live policy even after a block/unblock."""
                    return (self.active and self.epoch == epoch and not item.get('revoked')
                            and not self.blocked(item['author']))

                if row['direction'] == 'radio':
                    if private_pending or time.monotonic() - self.last_radio < 15:
                        continue
                    if state.get('statistics', {}).get('channel_utilization_percent', 0) >= 40:
                        continue
                    if not guard():
                        continue
                    # Journal uncertainty before non-idempotent RF submission, including crashes.
                    row['state'] = 'uncertain'
                    self._seen_dirty = True
                    self._save_seen()
                    self._handoff = row
                    try:
                        await self.send_radio(scope, self.unseal(row['text']), guard)
                        queue.remove(row)
                        self._seen_dirty = True
                        self._save_seen()
                        self.log('Public', 'radio_handoff', settings.source, settings.channel)
                    except Exception:
                        row['state'] = 'uncertain'
                        if row not in queue:
                            queue.appendleft(row)
                        self._seen_dirty = True
                        self._save_seen()
                        self.log('Public', 'radio_uncertain', settings.source, settings.channel)
                        raise
                    finally:
                        self.last_radio = time.monotonic()
                        self._handoff = None
                        if row.get('revoked'):
                            self.retire_blocked()
                else:
                    if state.get('chat_connected') is False:
                        continue
                    if sent_chat >= 5 or not guard():
                        continue
                    row['state'] = 'uncertain'
                    self._seen_dirty = True
                    self._save_seen()
                    self._handoff = row
                    try:
                        await self.send_chat(settings.source, self.unseal(row['text']),
                            self._operation_id(scope, row), guard)
                        queue.remove(row)
                        self._seen_dirty = True
                        self._save_seen()
                        sent_chat += 1
                        self.log('Public', 'chat_handoff', settings.source, settings.channel)
                    finally:
                        self._handoff = None
                        if row.get('revoked'):
                            self.retire_blocked()
                if self.batch is not None:
                    self.batch.discard(row['id'])
