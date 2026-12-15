"""Retire obsolete group forwarding choices without deleting a Briar account or queues."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app_profile import AppProfile
from briar_backend import BriarBackend
import secure_config


class PrivateProfileTests(unittest.TestCase):
    def test_profile_lock_survives_wipe_until_the_gui_releases_it(self):
        """The next instance cannot recreate an account while its predecessor is wiping it."""
        from gui_boot import _lock_profile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profile'
            lock = _lock_profile(path)
            try:
                profile = AppProfile(path)
                profile.load()
                with self.assertRaises(OSError):
                    _lock_profile(path)
                profile.wipe()
                self.assertFalse(path.exists())
                with self.assertRaises(OSError):
                    _lock_profile(path)
            finally:
                lock.unlock()
            _lock_profile(path).unlock()

    def test_gui_checks_profile_ownership_before_starting_without_an_activation_endpoint(self):
        """Simulate competing startup before the first GUI begins listening for activation."""
        import gui_boot

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profile'
            lock = gui_boot._lock_profile(path)
            try:
                with patch.object(gui_boot, 'QApplication'), patch.object(gui_boot, 'QFontDatabase'), \
                        patch.object(gui_boot, 'QLocalSocket') as socket, patch.object(gui_boot, 'QLocalServer') as server, \
                        patch.object(gui_boot, 'QMessageBox'), patch.object(gui_boot, 'AppProfile') as profile:
                    socket.return_value.waitForConnected.return_value = False
                    self.assertEqual(gui_boot.main(['--profile', str(path)]), 1)
                    server.return_value.listen.assert_not_called()
                    profile.assert_not_called()
            finally:
                lock.unlock()

    def test_loading_group_route_preserves_identity_and_native_account(self):
        """Protected migration removes only the obsolete forwarding choice."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'owned')
            profile.load()
            name, password = profile.values['nickname'], profile.values['account_password']
            profile.account.mkdir()
            marker = profile.account / 'fixture-account'
            marker.write_bytes(b'native encrypted account fixture')
            for kind in ('forum', 'blog'):
                value = dict(profile.values, route=dict(kind=kind, conversation_id='group-A'),
                             preferences=dict(close_to_tray=True), author_id='same-identity')
                secure_config.write(profile.path, value)
                profile.load()
                restored, protected = secure_config.read(profile.path)
                self.assertTrue(protected)
                self.assertIsNone(restored['route'])
                self.assertEqual(restored['nickname'], name)
                self.assertEqual(restored['account_password'], password)
                self.assertEqual(restored['author_id'], 'same-identity')
                self.assertTrue(restored['preferences']['close_to_tray'])
                self.assertEqual(marker.read_bytes(), b'native encrypted account fixture')
            profile.close()

    def test_private_route_survives_normal_save(self):
        """A selected private contact keeps its endpoint draft through protected persistence."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'owned')
            profile.load()
            route = dict(kind='private', author_id='author-A', peer_id=20, conversation_id='')
            profile.values['route'] = route
            profile.save()
            self.assertEqual(profile.load()['route'], route)
            profile.close()

    def test_english_is_default_and_explicit_language_survives_restart(self):
        """A fresh account uses English while a user-selected locale remains protected."""
        with tempfile.TemporaryDirectory() as directory:
            profile = AppProfile(Path(directory) / 'owned')
            self.assertEqual(profile.load()['language'], 'en')
            profile.values['language'] = 'zh'
            profile.save()
            self.assertEqual(profile.load()['language'], 'zh')
            profile.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows junction semantics')
    def test_profile_marker_cannot_be_redirected(self):
        """Reject an ownership marker that is a Windows junction."""
        from _winapi import CreateJunction
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'fixture-target'
            target.mkdir()
            profile = root / 'profile'
            profile.mkdir()
            marker = profile / '.meshbriar-profile'
            CreateJunction(str(target), str(marker))
            try:
                with self.assertRaisesRegex(ValueError, 'linked paths'):
                    AppProfile(profile)
                self.assertEqual(list(target.iterdir()), [])
            finally:
                marker.rmdir()


@unittest.skipUnless(os.name == 'nt', 'Windows junction semantics')
class NativeProfileOwnershipTests(unittest.IsolatedAsyncioTestCase):
    """Verify Briar startup validates account paths before changing ACLs or launching Java."""

    async def test_native_account_and_nested_paths_cannot_be_redirected(self):
        """Reject both a redirected account and a redirected native temporary directory."""
        from _winapi import CreateJunction
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'fixture-target'
            target.mkdir()
            for name in ('account', 'tmp'):
                with self.subTest(link=name):
                    account = root / ('profile-' + name) / 'account'
                    link = account if name == 'account' else account / 'tmp'
                    link.parent.mkdir(parents=True)
                    CreateJunction(str(target), str(link))
                    try:
                        backend = BriarBackend(root, account)
                        with patch('briar_backend.verify_assets'), patch('briar_backend._private_acl') as acl, \
                                patch('briar_backend.asyncio.create_subprocess_exec', new_callable=Mock) as subprocess:
                            with self.assertRaisesRegex(ValueError, 'linked paths'):
                                await backend.start('Fixture', 'fixture-password', lan=False,
                                                    bluetooth=False, internet=False)
                            acl.assert_not_called()
                            subprocess.assert_not_called()
                        self.assertEqual(list(target.iterdir()), [])
                    finally:
                        link.rmdir()


if __name__ == '__main__':
    unittest.main()
