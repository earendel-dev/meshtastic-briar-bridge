"""Own one official Briar JVM, its authenticated loopback API and native children."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

import httpx

from app_profile import require_plain_path, require_plain_tree
from secure_config import _private_acl
from windows_job import ProcessJob
from remote_contacts import NATIVE_ERRORS, RemoteContactError, validate_contact, contact_author

MAX_RESPONSE = 16 * 1024 * 1024


class BackendError(RuntimeError):
    """Expose a fixed diagnostic reason without native peer data or credentials."""

    def __init__(self, code, *, reason='', author_id=''):
        """Retain only recognized native contact reasons alongside the existing fixed error code."""
        super().__init__(code)
        self.reason = reason if isinstance(reason, str) and reason in NATIVE_ERRORS else ''
        self.author_id = contact_author(author_id) if self.reason == 'CONTACT_EXISTS' else ''


def free_ports() -> tuple[int, int]:
    """Allocate distinct loopback port candidates; native startup detects races."""
    with socket.socket() as first, socket.socket() as second:
        first.bind(('127.0.0.1', 0))
        second.bind(('127.0.0.1', 0))
        return first.getsockname()[1], second.getsockname()[1]


def verify_assets(root: Path) -> dict:
    """Verify every bundled Tor component before executing any native binary."""
    manifest = json.loads((root / 'data/tor_bundle.json').read_text(encoding='utf-8'))
    for relative, expected in manifest['files'].items():
        path = root / 'vendor/tor' / relative
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if path.is_symlink() or actual != expected:
            raise BackendError('component_integrity_failed')
    backend = json.loads((root / 'data/backend_bundle.json').read_text(encoding='utf-8'))
    for relative, expected in backend['files'].items():
        path = root / relative
        if not path.resolve().is_relative_to(root / 'vendor') or path.is_symlink():
            raise BackendError('backend_integrity_failed')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise BackendError('backend_integrity_failed')
    return manifest


class BriarBackend:
    """Serialize lifecycle transitions and keep secrets off argv and diagnostic output."""

    def __init__(self, root: Path, account: Path, asset_provider=None):
        """Bind a backend to one explicitly owned encrypted account directory."""
        self.root = root.resolve()
        self.account = account.absolute()
        self.process = None
        self.job = None
        self.client = None
        self.reader = None
        self._lock = asyncio.Lock()
        self._ready = None
        self._nonce = ''
        self._token = ''
        self.socks_port = 0
        self.control_port = 0
        self._epoch = 0
        self.asset_provider = asset_provider

    async def start(self, nickname: str, password: str, *, lan=True, bluetooth=True, internet=True,
                    previous_password=None, expected_author=None) -> dict:
        """Start offline, verify the actual instance nonce, and retain account identity."""
        async with self._lock:
            if self.process is not None:
                raise BackendError('backend_already_started')
            require_plain_path(self.account.parent)
            require_plain_path(self.account)
            await asyncio.to_thread(verify_assets, self.root)
            assets = self.root / 'vendor/tor'
            if self.asset_provider is not None:
                assets, _ = await asyncio.to_thread(self.asset_provider)
            self.account.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(require_plain_tree, self.account)
            marker = self.account / '.meshbriar-owner'
            if not marker.exists():
                if any(self.account.iterdir()):
                    raise BackendError('account_ownership_missing')
                marker.write_text('MeshBriarBridge/account/v1', encoding='ascii')
            if marker.is_symlink() or marker.read_text() != 'MeshBriarBridge/account/v1':
                raise BackendError('account_ownership_invalid')
            if os.name == 'nt':
                _private_acl(self.account, directory=True)
            temporary = self.account / 'tmp'
            temporary.mkdir(exist_ok=True)
            java = self.root / 'vendor/runtime/bin/java.exe'
            if getattr(sys, 'frozen', False):
                from runtime_cache import runtime_directory
                manifest = json.loads((self.root / 'data/backend_bundle.json').read_text())
                runtime = await asyncio.to_thread(runtime_directory, self.root, manifest)
                java = runtime / 'bin/java.exe'
            if not java.exists():
                java = self.root / 'vendor/jdk/bin/java.exe'
            self._token = secrets.token_urlsafe(48)
            self._nonce = secrets.token_hex(24)
            self.socks_port, self.control_port = free_ports()
            defaults = json.loads((assets / 'tor/pluggable_transports/pt_config.json').read_text())['bridges']
            launch = dict(nickname=nickname, password=password, auth_token=self._token,
                          nonce=self._nonce, socks_port=self.socks_port, control_port=self.control_port,
                          lan_enabled=bool(lan), bluetooth_enabled=bool(bluetooth),
                          internet_enabled=bool(internet), tor_root=str(assets),
                          transport='direct', bridges=[], bridge_defaults=defaults)
            if previous_password is not None:
                launch['previous_password'] = previous_password
            # The JVM accepts additional startup options from the environment.
            # Keep the native runtime environment while excluding those overrides.
            environment = os.environ.copy()
            for name in ('JDK_JAVA_OPTIONS', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS'):
                environment.pop(name, None)
            self._ready = asyncio.get_running_loop().create_future()
            client = None
            try:
                self.process = await asyncio.create_subprocess_exec(
                    str(java), '-Xmx384m', '-Djava.awt.headless=true',
                    '-Djava.io.tmpdir=' + str(temporary), '-Djna.tmpdir=' + str(temporary), '-jar',
                    str(self.root / 'vendor/briar/backend.jar'), '--data-dir', str(self.account),
                    cwd=self.account, env=environment, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    limit=64 * 1024, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                # The JVM waits for stdin; its native children cannot start before
                # this kill-on-close ownership boundary has been established.
                self.job = ProcessJob(self.process)
                self.reader = asyncio.create_task(self._read_stdout())
                self.process.stdin.write(json.dumps(launch, separators=(',', ':')).encode() + b'\n')
                await self.process.stdin.drain()
                self.process.stdin.close()
                launch.clear()
                ready = await asyncio.wait_for(asyncio.shield(self._ready), 120)
                client = httpx.AsyncClient(
                    base_url=f'http://127.0.0.1:{ready["port"]}/v1/',
                    headers={'Authorization': 'Bearer ' + self._token},
                    trust_env=False, follow_redirects=False, timeout=15)
                status = await self._request(client, 'GET', 'bridge/status')
                if (not isinstance(status, dict) or status.get('nonce') != self._nonce
                        or type(status.get('protocol')) is not int or status['protocol'] != 1
                        or not contact_author(status.get('authorId'))):
                    raise BackendError('backend_identity_mismatch')
                if expected_author is not None and status['authorId'] != expected_author:
                    raise BackendError('account_identity_changed')
                self.client = client
                return status
            except BaseException:
                launch.clear()
                if client is not None:
                    with contextlib.suppress(Exception):
                        await client.aclose()
                await self._stop()
                raise

    async def _read_stdout(self):
        """Accept only a bounded, typed readiness frame and discard native output."""
        try:
            while line := await self.process.stdout.readline():
                if line.startswith(b'MESHBRIAR_READY '):
                    frame = json.loads(line[len(b'MESHBRIAR_READY '):])
                    if (frame.get('nonce') != self._nonce or frame.get('protocol') != 1
                            or type(frame.get('port')) is not int or not 1024 <= frame['port'] <= 65535):
                        raise BackendError('invalid_readiness_frame')
                    if not self._ready.done():
                        self._ready.set_result(frame)
                elif line.startswith(b'MESHBRIAR_ERROR '):
                    raise BackendError('native_initialization_failed')
            if not self._ready.done():
                self._ready.set_exception(BackendError('backend_exited_before_ready'))
        except Exception:
            if not self._ready.done():
                self._ready.set_exception(BackendError('native_initialization_failed'))

    async def request(self, method: str, path: str, payload=None, *, params=None):
        """Read bounded JSON from the owned loopback process without proxy or redirects."""
        client, process = self.client, self.process
        if client is None or process is None or process.returncode is not None:
            raise BackendError('backend_unavailable')
        return await self._request(client, method, path, payload, params=params)

    async def _request(self, client, method, path, payload=None, *, params=None):
        """Read through the specified generation, including its unpublished readiness probe."""
        if path.startswith(('/', '\\')) or ':' in path or '..' in path:
            raise ValueError('Invalid local API path')
        try:
            async with asyncio.timeout(20), client.stream(method, path, json=payload, params=params,
                    headers={'Accept-Encoding': 'identity'}) as response:
                unencoded = response.headers.get('Content-Encoding', 'identity').strip().lower() == 'identity'
                if response.status_code < 200 or response.status_code >= 300:
                    reason = author_id = ''
                    if unencoded and method == 'POST' and path == 'contacts/add/pending':
                        body = bytearray()
                        oversized = False
                        async for chunk in response.aiter_bytes(chunk_size=4096):
                            if len(body) + len(chunk) > 4096:
                                oversized = True
                                break
                            body.extend(chunk)
                        if not oversized:
                            try:
                                document = json.loads(body)
                                if isinstance(document, dict) and document.get('error') in NATIVE_ERRORS:
                                    reason = document['error']
                                    if reason == 'CONTACT_EXISTS':
                                        author_id = contact_author(document.get('remoteAuthorId'))
                            except (ValueError, TypeError, RecursionError):
                                pass
                    raise BackendError(f'local_api_http_{response.status_code}', reason=reason, author_id=author_id)
                if not unencoded:
                    raise BackendError('local_api_response_encoding')
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > MAX_RESPONSE:
                        raise BackendError('local_api_response_too_large')
                    data.extend(chunk)
                return json.loads(data) if data else None
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
            raise BackendError('local_api_request_failed') from None

    async def add_remote_contact(self, link, alias):
        """Create an offline-capable pending contact and return only bounded domain failures."""
        link, alias = validate_contact(link, alias)
        try:
            own = await self.request('GET', 'contacts/add/link')
            if isinstance(own, dict) and link == own.get('link', '').strip().lower():
                raise RemoteContactError('remote_own_link')
            return await self.request('POST', 'contacts/add/pending', dict(link=link, alias=alias))
        except BackendError as error:
            code = {'INVALID_LINK': 'remote_invalid_link', 'INVALID_PUBLIC_KEY': 'remote_invalid_link',
                    'CONTACT_EXISTS': 'remote_already_contact', 'PENDING_EXISTS': 'remote_already_pending'}.get(error.reason,
                                                                                                           'remote_request_failed')
            raise RemoteContactError(code, author_id=error.author_id) from None

    async def send_private(self, contact: dict, text: str, operation: str | None = None):
        """Bind each retryable send to its authenticated author and stable operation ID."""
        return await self.request('POST', 'bridge/messages/send', dict(
            contactId=contact['contactId'], authorId=contact['author']['id'],
            operationId=operation or secrets.token_hex(24), text=text))

    async def read_private(self, contact: dict, message_id=None):
        """Read a bounded conversation snapshot with an atomic native author check."""
        params = dict(contactId=contact['contactId'], authorId=contact['author']['id'])
        if message_id is not None:
            params['messageId'] = message_id
        return await self.request('GET', 'bridge/messages', params=params)

    async def read_channel(self, kind, group, author=None, message_id=None):
        """Read an exact native forum/blog namespace instead of the combined administrator feed."""
        if kind not in ('forum', 'blog'):
            raise ValueError('Unsupported channel kind')
        params = dict(group=group)
        if kind == 'blog':
            params['authorId'] = author
        if message_id is not None:
            params['messageId'] = message_id
        path = 'bridge/forum/posts' if kind == 'forum' else 'bridge/blog/posts'
        return await self.request('GET', path, params=params)

    async def send_forum(self, group, text, operation):
        """Publish one retryable radio-origin post to the explicitly selected forum only."""
        return await self.request('POST', 'bridge/forum/send',
            dict(groupId=group, text=text, operationId=operation))

    async def events(self):
        """Authenticate the owned event stream with proxy inheritance explicitly disabled."""
        from websockets.asyncio.client import connect
        client, token = self.client, self._token
        if client is None:
            raise BackendError('backend_unavailable')
        uri = f'ws://127.0.0.1:{client.base_url.port}/v1/ws'
        async with connect(uri, proxy=None, compression=None, max_size=256 * 1024,
                           max_queue=32, open_timeout=5, close_timeout=2,
                           ping_interval=20, ping_timeout=20) as connection:
            if self.client is not client:
                raise BackendError('backend_unavailable')
            await connection.send(token)
            async for raw in connection:
                if self.client is not client:
                    raise BackendError('backend_unavailable')
                if not isinstance(raw, str):
                    raise BackendError('invalid_native_event')
                try:
                    event = json.loads(raw)
                except (ValueError, RecursionError):
                    raise BackendError('invalid_native_event') from None
                if (not isinstance(event, dict) or event.get('type') != 'event'
                        or not isinstance(event.get('name'), str) or not isinstance(event.get('data'), dict)):
                    raise BackendError('invalid_native_event')
                yield event

    async def set_tor(self, enabled: bool, transport='direct', bridges=()):
        """Apply ordered native Tor permission without replacing the account or keys."""
        self._epoch += 1
        return await self.request('POST', 'bridge/tor', dict(
            epoch=self._epoch, enabled=enabled, transport=transport, bridges=list(bridges)))

    async def stop(self):
        """Drain native services, then terminate every remaining owned native child."""
        async with self._lock:
            await self._stop()

    async def _stop(self):
        """Release one lifecycle generation even when graceful shutdown fails."""
        try:
            if self.client is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.request('POST', 'bridge/shutdown', {}), 3)
                client, self.client = self.client, None
                with contextlib.suppress(Exception):
                    await client.aclose()
            if self.process is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.process.wait(), 10)
        finally:
            if self.job is not None:
                self.job.close()
                self.job = None
            if self.process is not None:
                if self.process.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        self.process.kill()
                await self.process.wait()
                self.process = None
            if self.reader is not None:
                self.reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.reader
                self.reader = None
            if self._ready is not None:
                if self._ready.done() and not self._ready.cancelled():
                    self._ready.exception()
                else:
                    self._ready.cancel()
                self._ready = None
            self._token = self._nonce = ''
