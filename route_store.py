"""Persist bounded, identity-scoped forwarding queues in an authenticated profile envelope."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import secrets
import time

import secure_config

MAX_ITEMS = 200
MAX_SEEN = 1000
MAX_MESSAGE_BYTES = 32768


@dataclass(frozen=True)
class Route:
    """Bind a route to cryptographic endpoints rather than mutable display labels."""
    author_id: str
    radio_id: int
    peer_id: int
    peer_key: str
    kind: str = 'private'
    conversation_id: str = ''

    @property
    def key(self):
        """Derive an opaque namespace from every security-relevant endpoint."""
        fields = asdict(self)
        if self.kind == 'private' and not self.conversation_id:
            fields.pop('kind')
            fields.pop('conversation_id')
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


class RouteStore:
    """Freeze queues across route changes while preventing cross-conversation delivery."""

    def __init__(self, path: Path, profile: Path):
        """Load authenticated state and reject corrupt or unbounded queue documents."""
        self.path, self.profile = path, profile
        self.routes = {}
        if path.exists():
            document, protected = secure_config.read(path, profile=profile)
            if not protected or document.get('version') != 1:
                raise ValueError('Invalid protected route store')
            self.routes = document.get('routes', {})
            self._validate()

    def _validate(self):
        """Reject oversized or malformed restored state before routing any content."""
        if not isinstance(self.routes, dict) or len(self.routes) > 16:
            raise ValueError('Invalid route count')
        for key, value in self.routes.items():
            if len(key) != 64 or not isinstance(value, dict):
                raise ValueError('Invalid route namespace')
            if (not isinstance(value.get('seen'), list) or len(value['seen']) > MAX_SEEN
                    or not isinstance(value.get('queue'), list) or len(value['queue']) > MAX_ITEMS):
                raise ValueError('Invalid route bounds')
            for row in value['queue']:
                if (not isinstance(row, dict) or row.get('direction') not in ('radio', 'briar')
                        or not isinstance(row.get('text'), str)
                        or len(row['text'].encode()) > MAX_MESSAGE_BYTES
                        or not isinstance(row.get('operation'), str) or len(row['operation']) != 48
                        or ('source_author' in row and (not isinstance(row['source_author'], str)
                            or not row['source_author'] or len(row['source_author']) > 256))
                        or row.get('state') not in ('queued', 'handoff', 'pending_ack', 'uncertain', 'failed')):
                    raise ValueError('Invalid queue entry')

    def enqueue(self, route: Route, direction: str, message_id: str, text: str, source_author=None) -> bool:
        """Atomically retain a newly observed message, preserving it when the queue is full."""
        if direction not in ('radio', 'briar') or not text or len(text.encode()) > MAX_MESSAGE_BYTES:
            raise ValueError('Unsupported message')
        key = route.key
        scope = self.routes.get(key)
        empty = None
        if scope is None:
            if len(self.routes) >= 16:
                empty = next((key for key, row in self.routes.items() if not row['queue']), None)
                if empty is None:
                    raise OverflowError('All retained routes have pending messages')
            scope = dict(seen=[], queue=[])
        identity = hashlib.sha256((direction + ':' + message_id).encode()).hexdigest()
        if identity in scope['seen']:
            return False
        if len(scope['queue']) >= MAX_ITEMS:
            raise OverflowError('Forwarding queue is full')
        row = dict(direction=direction, identity=identity, text=text,
                   operation=secrets.token_hex(24), state='queued', created=time.time())
        if source_author is not None:
            row['source_author'] = source_author
        previous = self.routes.copy()
        if empty is not None:
            del self.routes[empty]
        self.routes[key] = dict(scope, seen=(scope['seen'] + [identity])[-MAX_SEEN:],
                                queue=scope['queue'] + [row])
        try:
            self.save()
        except Exception:
            self.routes = previous
            raise
        return True

    def pending(self, route: Route, direction: str):
        """Return immutable snapshots for only the selected route and direction."""
        return [dict(row) for row in self.routes.get(route.key, {}).get('queue', [])
                if row['direction'] == direction and row['state'] == 'queued']

    def transition(self, route: Route, operation: str, state: str):
        """Commit a delivery transition before a non-idempotent radio handoff."""
        if state not in ('queued', 'handoff', 'pending_ack', 'uncertain', 'failed', 'complete'):
            raise ValueError('Invalid queue transition')
        scope = self.routes.get(route.key)
        if scope is None:
            raise KeyError('Unknown route')
        previous = scope['queue']
        queue = previous.copy()
        index = next(index for index, row in enumerate(queue) if row['operation'] == operation)
        if state == 'complete':
            queue.pop(index)
        else:
            row = dict(queue[index], state=state)
            if state == 'pending_ack':
                row['submitted'] = time.time()
            queue[index] = row
        scope['queue'] = queue
        try:
            self.save()
        except Exception:
            scope['queue'] = previous
            raise

    def recover(self):
        """Mark interrupted radio handoffs uncertain; never silently resend them."""
        self.expire_handoffs()

    def expire_handoffs(self, now=None):
        """Persist restart recovery or expired acknowledgements before exposing them."""
        replacement = self.routes.copy()
        for key, scope in self.routes.items():
            queue = []
            for row in scope['queue']:
                if now is None:
                    expired = row['state'] in ('handoff', 'pending_ack')
                else:
                    expired = row['state'] == 'pending_ack' and now - row.get('submitted', row['created']) >= 300
                queue.append(dict(row, state='uncertain') if expired else row)
            if queue != scope['queue']:
                replacement[key] = dict(scope, queue=queue)
        if replacement == self.routes:
            return
        previous, self.routes = self.routes, replacement
        try:
            self.save()
        except Exception:
            self.routes = previous
            raise

    def save(self):
        """Atomically seal the complete bounded route document under its profile key."""
        self._validate()
        if len(json.dumps(self.routes, ensure_ascii=False).encode('utf-8')) > 800_000:
            raise OverflowError('Protected forwarding store is full')
        secure_config.write(self.path, dict(version=1, routes=self.routes), profile=self.profile)
