"""Check protected native-account password preparation and crash recovery state."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import AsyncMock
from types import SimpleNamespace

from app_profile import AppProfile
from briar_backend import BackendError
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
