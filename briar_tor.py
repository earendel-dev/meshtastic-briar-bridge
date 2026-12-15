"""Control Briar's owned Tor network without replacing its hidden-service owner."""
import asyncio
import contextlib
import hmac
import re
import secrets
import time


_SERVER_AUTH = b'Tor safe cookie authentication server-to-controller hash'
_CLIENT_AUTH = b'Tor safe cookie authentication controller-to-server hash'
_AUTH_CHALLENGE = re.compile(r'AUTHCHALLENGE SERVERHASH=([a-fA-F0-9]{64}) SERVERNONCE=([a-fA-F0-9]{64})')


class BriarTor:
    """Keep smart transport attempts cancellable and fail closed on disconnect."""

    def __init__(self, backend):
        """Bind all control operations to the backend's private cookie and loopback port."""
        self.backend = backend
        self.task = None
        self._generation = 0
        self._last_newnym = 0
        self.enabled = False
        self.allowed = True
        self.state = dict(status='disconnected', progress=0, transport='direct', error='')

    async def connect(self, transport='auto', bridges=()):
        """Replace only the network bootstrap task; account/contact identities remain intact."""
        if not self.allowed:
            raise ValueError('Briar internet transport disabled in settings')
        self._generation += 1
        generation = self._generation
        self.enabled = True
        await self._cancel_pending()
        if generation != self._generation:
            return
        if self.backend.client is not None:
            await self.backend.set_tor(False)
        if generation != self._generation:
            return
        self.state = dict(status='connecting', progress=0, transport=transport, error='')
        self.task = asyncio.create_task(self._bootstrap(generation, transport, tuple(bridges)))

    async def set_allowed(self, allowed):
        """Revoke pending network intent before yielding when settings disable internet."""
        if type(allowed) is not bool:
            raise ValueError('Invalid internet permission')
        self.allowed = allowed
        if not allowed:
            await self.disconnect()

    async def _bootstrap(self, generation, transport, bridges):
        """Try reviewed transports in sequence and disable traffic if every attempt fails."""
        choices = [('direct', 120), ('obfs4', 180), ('snowflake', 240)] if transport == 'auto' else [(transport, 300)]
        try:
            for choice, budget in choices:
                if generation != self._generation:
                    return
                await self.backend.set_tor(True, choice, bridges)
                if generation != self._generation:
                    return
                self.state.update(transport=choice, progress=0)
                deadline = time.monotonic() + budget
                while time.monotonic() < deadline and generation == self._generation:
                    try:
                        rows = await self.control('GETINFO status/bootstrap-phase')
                        if generation != self._generation:
                            return
                        progress = max((int(m[1]) for row in rows if (m := re.search(r'PROGRESS=(\d+)', row))), default=0)
                        self.state['progress'] = min(100, progress)
                        if progress == 100:
                            self.state.update(status='connected', error='')
                            return
                    except (OSError, ValueError, TimeoutError):
                        pass
                    await asyncio.sleep(2)
            if generation != self._generation:
                return
            await self.backend.set_tor(False, choices[-1][0], bridges)
            if generation == self._generation:
                self.state.update(status='failed', error='bootstrap_timeout')
        except asyncio.CancelledError:
            raise
        except Exception:
            if generation == self._generation:
                self.state.update(status='failed', error='tor_control_failed')
                with contextlib.suppress(Exception):
                    await self.backend.set_tor(False)

    async def control(self, command):
        """Prove the controller's peer knows the native cookie before sending a command."""
        if '\r' in command or '\n' in command or len(command) > 1024:
            raise ValueError('Invalid control command')
        cookie_path = self.backend.account / 'tor/.tor/control_auth_cookie'
        async with asyncio.timeout(5):
            with cookie_path.open('rb') as stream:
                cookie = stream.read(33)
            if len(cookie) != 32:
                raise ValueError('Invalid native cookie')
            reader, writer = await asyncio.open_connection('127.0.0.1', self.backend.control_port, limit=65536)
            try:
                nonce = secrets.token_bytes(32)
                writer.write(b'AUTHCHALLENGE SAFECOOKIE ' + nonce.hex().encode('ascii') + b'\r\n')
                await writer.drain()
                reply = await self._response(reader)
                challenge = _AUTH_CHALLENGE.fullmatch(reply[0]) if len(reply) == 1 else None
                if challenge is None:
                    raise OSError('Invalid Tor control authentication challenge')
                proof = cookie + nonce + bytes.fromhex(challenge[2])
                if not hmac.compare_digest(bytes.fromhex(challenge[1]), hmac.digest(_SERVER_AUTH, proof, 'sha256')):
                    raise OSError('Tor control server authentication failed')
                auth = hmac.digest(_CLIENT_AUTH, proof, 'sha256')
                writer.write(b'AUTHENTICATE ' + auth.hex().encode('ascii') + b'\r\n')
                await writer.drain()
                await self._response(reader)
                writer.write(command.encode('ascii') + b'\r\n')
                await writer.drain()
                return await self._response(reader)
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()

    @staticmethod
    async def _response(reader):
        """Read only bounded successful single-command Tor replies, never unsolicited blobs."""
        result = []
        for _ in range(64):
            line = await reader.readline()
            if len(line) > 8192 or len(line) < 4 or line[:3] != b'250' or line[3:4] == b'+':
                raise OSError('Tor control operation failed')
            result.append(line[4:].decode('utf-8', errors='replace').strip())
            if line[3:4] == b' ':
                return result
        raise OSError('Tor control reply exceeds bound')

    async def new_circuit(self):
        """Request new outbound circuits while preserving Briar's onion-service identity."""
        if self.state['status'] != 'connected' or time.monotonic() - self._last_newnym < 10:
            raise ValueError('New circuit unavailable')
        await self.control('SIGNAL NEWNYM')
        self._last_newnym = time.monotonic()

    async def _cancel_pending(self):
        """Drain only the currently owned bootstrap task without overwriting newer intent."""
        task, self.task = self.task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def disconnect(self, retain_permission=False):
        """Cancel pending attempts and close internet access through the native permission gate."""
        self._generation += 1
        generation = self._generation
        if not retain_permission:
            self.enabled = False
        status = 'reconnecting' if retain_permission else 'disconnected'
        self.state.update(status=status, progress=0, error='')
        await self._cancel_pending()
        if generation != self._generation or self.backend.client is None:
            return
        try:
            await self.backend.set_tor(False)
        except Exception:
            if generation == self._generation:
                self.state.update(status='failed', error='tor_control_failed')
            raise
