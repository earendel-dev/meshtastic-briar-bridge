"""Check protected native-account password preparation and crash recovery state."""
import asyncio
import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace

from app_profile import AppProfile
from briar_backend import BackendError, BriarBackend
from bridge_engine import BridgeEngine


class AccountPasswordTests(unittest.TestCase):
    """Keep unique credentials and migration journals separate from account identity."""

    def test_new_accounts_have_distinct_secrets(self):
        """Generate at least 256 bits of randomness for each independent profile."""
        with tempfile.TemporaryDirectory() as directory:
            first, second = (AppProfile(Path(directory) / name) for name in ('one', 'two'))
            try:
                a, b = first.load(), second.load()
                self.assertNotEqual(a['account_password'], b['account_password'])
                self.assertGreaterEqual(len(a['account_password']), 43)
                self.assertEqual(first.account_credentials(), (a['account_password'], None))
            finally:
                first.close()
                second.close()

    def test_journal_survives_restart_and_commit_removes_legacy(self):
        """Recover before or after native rotation without changing the new target secret."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profile'
            profile = AppProfile(path)
            profile.load()['account_password'] = '1234567890'
            profile.values['author_id'] = 'unchanged'
            profile.save()
            target, previous = profile.account_credentials()
            self.assertNotEqual(target, previous)
            # Reopening models a crash after the protected journal was written.
            reopened = AppProfile(path)
            reopened.load()
            self.assertEqual(reopened.account_credentials(), (target, previous))
            reopened.confirm_account_password(target)
            again = AppProfile(path)
            values = again.load()
            self.assertEqual(again.account_credentials(), (target, None))
            self.assertNotIn('pending_account_password', values)
            self.assertEqual(values['author_id'], 'unchanged')
            profile.close()
            reopened.close()
            again.close()

    def test_failed_migration_commit_retains_both_credentials(self):
        """A failed commit must leave the same recoverable password pair in memory and on disk."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'profile')
            profile.load()['account_password'] = '1234567890'
            profile.save()
            target, previous = profile.account_credentials()
            with patch('secure_config.write', side_effect=OSError('fixture disk failure')):
                with self.assertRaises(OSError):
                    profile.confirm_account_password(target)
            self.assertEqual(profile.account_credentials(), (target, previous))
            reopened = AppProfile(profile.directory)
            reopened.load()
            self.assertEqual(reopened.account_credentials(), (target, previous))
            profile.confirm_account_password(target)
            self.assertEqual(profile.account_credentials(), (target, None))
            profile.close()
            reopened.close()

    def test_failed_journal_is_retried_before_native_work(self):
        """Never return migration credentials until their recovery journal is persisted."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'profile')
            profile.load()['account_password'] = '1234567890'
            profile.save()
            with patch('secure_config.write', side_effect=OSError('fixture disk failure')):
                with self.assertRaises(OSError):
                    profile.account_credentials()
            target, previous = profile.account_credentials()
            reopened = AppProfile(profile.directory)
            reopened.load()
            self.assertEqual(reopened.account_credentials(), (target, previous))
            profile.close()
            reopened.close()


class PasswordIdentityTests(unittest.IsolatedAsyncioTestCase):
    """Require the existing author identity before retiring migration credentials."""

    async def test_identity_mismatch_preserves_recovery_journal(self):
        """Stop an unexpected native identity without confirming the new credential."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'profile')
            profile.load().update(account_password='1234567890', author_id='expected')
            profile.save()
            backend = SimpleNamespace(start=AsyncMock(return_value={'authorId': 'different'}),
                                      stop=AsyncMock())
            state = SimpleNamespace(profile=profile, backend=backend, active=True)
            with self.assertRaises(BackendError):
                await BridgeEngine._open_backend(state)
            self.assertFalse(state.active)
            backend.stop.assert_awaited_once()
            self.assertEqual(profile.values['account_password'], '1234567890')
            target, previous = profile.account_credentials()
            self.assertEqual(backend.start.call_args.args[1], target)
            self.assertEqual(backend.start.call_args.kwargs['previous_password'], previous)
            profile.close()

    async def test_native_ipc_is_unavailable_until_account_identity_is_confirmed(self):
        """A parallel request cannot use the replacement process while identity verification waits."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'vendor/tor/tor/pluggable_transports/pt_config.json'
            config.parent.mkdir(parents=True)
            config.write_text('{"bridges": {}}', encoding='utf-8')
            backend = BriarBackend(root, Path(directory) / 'account')
            ready_read, release_probe = asyncio.Event(), asyncio.Event()
            client = SimpleNamespace(aclose=AsyncMock())
            process = SimpleNamespace(stdin=SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock()),
                                      returncode=0, wait=AsyncMock())
            actual = base64.b64encode(b'B' * 32).decode('ascii')
            expected = base64.b64encode(b'A' * 32).decode('ascii')

            async def announce():
                """Complete the fixture process's readiness announcement."""
                backend._ready.set_result({'port': 27809})

            async def read_identity(transport, method, path):
                """Hold identity verification while the client remains unpublished."""
                self.assertIs(transport, client)
                self.assertEqual((method, path), ('GET', 'bridge/status'))
                ready_read.set()
                await release_probe.wait()
                return {'protocol': 1, 'nonce': backend._nonce, 'authorId': actual}

            environment = {name: 'fixture' for name in ('JDK_JAVA_OPTIONS', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS')}
            with patch('briar_backend.verify_assets'), patch('briar_backend.ProcessJob'), \
                    patch.dict('briar_backend.os.environ', environment | {'BRIDGE_TEST_ENV': 'keep'}), \
                    patch('briar_backend.asyncio.create_subprocess_exec', return_value=process) as spawn, \
                    patch('briar_backend.httpx.AsyncClient', return_value=client), \
                    patch.object(backend, '_read_stdout', announce), patch.object(backend, '_request', read_identity):
                startup = asyncio.create_task(backend.start('Fixture', 'password',
                    lan=False, bluetooth=False, internet=False, expected_author=expected))
                await asyncio.wait_for(ready_read.wait(), 10)
                child_environment = spawn.call_args.kwargs['env']
                self.assertTrue(environment.keys().isdisjoint(child_environment))
                self.assertEqual(child_environment['BRIDGE_TEST_ENV'], 'keep')
                self.assertIsNone(backend.client)
                with self.assertRaisesRegex(BackendError, '^backend_unavailable$'):
                    await backend.request('GET', 'forums')
                release_probe.set()
                with self.assertRaisesRegex(BackendError, '^account_identity_changed$'):
                    await startup
                self.assertIsNone(backend.client)
                self.assertIsNone(backend.process)
                client.aclose.assert_awaited_once()
