"""Verify overlapping Tor actions cannot resurrect networking after the latest disconnect."""
import asyncio
import hmac
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from briar_tor import BriarTor
from tor_updates import TorUpdater, bundle_root, bundled_manifest


class DeferredBackend:
    """Hold the first native disable request to expose an actual coroutine interleaving."""

    def __init__(self):
        """Initialize a controllable native request boundary."""
        self.client = object()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def set_tor(self, enabled, *args):
        """Delay only the first operation and record whether a later enable was attempted."""
        self.calls.append(enabled)
        if len(self.calls) == 1:
            self.entered.set()
            await self.release.wait()


class TorIntentTests(unittest.IsolatedAsyncioTestCase):
    """Exercise action ordering without assuming any particular internet availability."""

    async def test_settings_revocation_wins_over_pending_connect(self):
        """Disabling internet while Connect is suspended must suppress every enable request."""
        backend = DeferredBackend()
        controller = BriarTor(backend)
        pending = asyncio.create_task(controller.connect('direct'))
        await backend.entered.wait()
        await controller.set_allowed(False)
        backend.release.set()
        await pending
        self.assertFalse(controller.allowed)
        self.assertFalse(controller.enabled)
        self.assertIsNone(controller.task)
        self.assertNotIn(True, backend.calls)
        with self.assertRaises(ValueError):
            await controller.connect()
        await controller.set_allowed(True)
        self.assertFalse(controller.enabled)
        self.assertIsNone(controller.task)

    async def test_invalid_permission_cannot_revoke_or_grant_access(self):
        """Reject truthy strings and numbers rather than treating them as policy booleans."""
        controller = BriarTor(DeferredBackend())
        for value in ('false', 0, 1, None):
            with self.assertRaises(ValueError):
                await controller.set_allowed(value)
        self.assertTrue(controller.allowed)

    async def test_disconnect_wins_over_pending_connect(self):
        """A delayed older Connect must not create a bootstrap task after a later Disconnect."""
        backend = DeferredBackend()
        controller = BriarTor(backend)
        pending = asyncio.create_task(controller.connect('direct'))
        await backend.entered.wait()
        await controller.disconnect()
        backend.release.set()
        await pending
        self.assertFalse(controller.enabled)
        self.assertIsNone(controller.task)
        self.assertEqual(controller.state['status'], 'disconnected')
        self.assertNotIn(True, backend.calls)

    async def test_new_connection_wins_while_old_disconnect_drains(self):
        """A delayed disconnect must leave the newer native transport selected."""
        backend = DeferredBackend()
        backend.release.set()
        controller = BriarTor(backend)
        started, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def previous_bootstrap():
            """Hold bootstrap cancellation while the new transport starts."""
            try:
                started.set()
                await asyncio.Future()
            finally:
                draining.set()
                await release.wait()

        controller.task = asyncio.create_task(previous_bootstrap())
        await started.wait()
        disconnect = asyncio.create_task(controller.disconnect())
        await draining.wait()
        try:
            with patch.object(controller, 'control', AsyncMock(return_value=['PROGRESS=100'])):
                await controller.connect('obfs4')
                await controller.task
        finally:
            release.set()
            await disconnect
        self.assertEqual(backend.calls, [False, True])
        self.assertTrue(controller.enabled)
        self.assertEqual(controller.state['status'], 'connected')
        self.assertEqual(controller.state['transport'], 'obfs4')

    async def test_recovery_pause_keeps_permission_but_user_stop_revokes_it(self):
        """A native restart may preserve permission only until the user explicitly disconnects."""
        backend = DeferredBackend()
        backend.release.set()
        controller = BriarTor(backend)
        controller.enabled = True
        await controller.disconnect(retain_permission=True)
        self.assertTrue(controller.enabled)
        await controller.disconnect()
        self.assertFalse(controller.enabled)


class TorControlAuthenticationTests(unittest.IsolatedAsyncioTestCase):
    """Verify a Tor control request proves the server's cookie knowledge first."""

    async def test_safe_cookie_requires_server_proof(self):
        """Only a valid challenge may authorize a client proof and control command."""
        cookie = b'C' * 32
        client_nonce = b'c' * 32
        server_nonce = b's' * 32
        payload = cookie + client_nonce + server_nonce
        server_hash = hmac.digest(b'Tor safe cookie authentication server-to-controller hash', payload, 'sha256')
        auth_hash = hmac.digest(b'Tor safe cookie authentication controller-to-server hash', payload, 'sha256')
        with TemporaryDirectory() as scope:
            account = Path(scope)
            cookie_file = account / 'tor/.tor/control_auth_cookie'
            cookie_file.parent.mkdir(parents=True)
            cookie_file.write_bytes(cookie)
            controller = BriarTor(SimpleNamespace(account=account, control_port=9900))
            initiate = b'AUTHCHALLENGE SAFECOOKIE ' + client_nonce.hex().encode() + b'\r\n'
            command = 'GETINFO status/bootstrap-phase'
            for hash_value in (server_hash, b'x' * 32):
                with self.subTest(valid=hash_value == server_hash):
                    challenge = f'250 AUTHCHALLENGE SERVERHASH={hash_value.hex()} SERVERNONCE={server_nonce.hex()}\r\n'
                    reader = SimpleNamespace(readline=AsyncMock(side_effect=[challenge.encode(), b'250 OK\r\n', b'250 OK\r\n']))
                    writer = SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock(), wait_closed=AsyncMock())
                    with patch('briar_tor.asyncio.open_connection', AsyncMock(return_value=(reader, writer))), \
                            patch('briar_tor.secrets.token_bytes', return_value=client_nonce):
                        if hash_value == server_hash:
                            self.assertEqual(await controller.control(command), ['OK'])
                            self.assertEqual([args[0] for args, _ in writer.write.call_args_list],
                                             [initiate, b'AUTHENTICATE ' + auth_hash.hex().encode() + b'\r\n',
                                              command.encode() + b'\r\n'])
                        else:
                            with self.assertRaisesRegex(OSError, 'server authentication failed'):
                                await controller.control(command)
                            writer.write.assert_called_once_with(initiate)
                    writer.close.assert_called_once_with()
                    writer.wait_closed.assert_awaited_once_with()


class ComponentMetadataTests(unittest.TestCase):
    def test_incomplete_selector_falls_back_to_the_bundled_component(self):
        """A selector whose JSON has the wrong structure cannot block startup."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pointer = root / 'current.json'
            updater = TorUpdater(Mock(), root=root)
            self.addCleanup(updater._executor.shutdown)
            expected = (bundle_root(), bundled_manifest()['version'])
            for value in (b'null', b'[]', b'{"version": null}', b' ' * 4097):
                with self.subTest(value=value[:30]):
                    pointer.write_bytes(value)
                    self.assertEqual(updater.selected_assets(), expected)
                    self.assertEqual(updater.snapshot()['status'], 'invalid')

    def test_corrupt_markers_keep_unverified_directories(self):
        """Cleanup ignores incomplete markers and continues without removing their trees."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            updater = TorUpdater(Mock(), root=root)
            self.addCleanup(updater._executor.shutdown)
            component = root / '99.0.1'
            component.mkdir()
            (component / '.component.json').write_text('[]', encoding='ascii')
            self.assertFalse(updater._owned_component(component))
            stage = root / ('.update-' + 'b' * 32)
            stage.mkdir()
            (stage / '.stage.json').write_text('null', encoding='ascii')
            updater._clean_stages()
            self.assertTrue(component.is_dir())
            self.assertTrue(stage.is_dir())


if __name__ == '__main__':
    unittest.main()
