"""Verify real protected queue storage and conversation-isolation failure cases."""
import tempfile
from pathlib import Path
import unittest

from app_profile import AppProfile
from route_store import Route, RouteStore
import secure_config


class RouteStoreTests(unittest.TestCase):
    """Exercise encryption, durable transitions and identity changes with actual DPAPI."""

    def setUp(self):
        """Create a uniquely owned temporary profile for each independent storage case."""
        self.temp = tempfile.TemporaryDirectory()
        self.profile = AppProfile(Path(self.temp.name) / 'profile')
        self.profile.load()
        self.path = self.profile.directory / 'profile.history'
        self.store = RouteStore(self.path, self.profile.path)
        self.route = Route('author-A', 1, 2, 'public-key-A')

    def tearDown(self):
        """Release cached keys before removing the fixture's owned data."""
        secure_config.forget(self.profile.path)
        self.temp.cleanup()

    def test_ciphertext_and_password_change_preserve_queue(self):
        """Queue text must never occur in either the profile or history envelope."""
        text = 'A unique private forwarding payload'
        self.assertTrue(self.store.enqueue(self.route, 'briar', 'incoming-1', text))
        self.assertNotIn(text.encode(), self.path.read_bytes())
        secure_config.change_password(self.profile.path, 'a sufficiently long fixture password')
        secure_config.forget(self.profile.path)
        with self.assertRaises(secure_config.PasswordRequired):
            RouteStore(self.path, self.profile.path)
        secure_config.unlock(self.profile.path, 'a sufficiently long fixture password')
        restored = RouteStore(self.path, self.profile.path)
        self.assertEqual(restored.pending(self.route, 'briar')[0]['text'], text)

    def test_rename_cannot_change_identity_or_merge_routes(self):
        """A different key or author cannot read an existing conversation queue."""
        self.store.enqueue(self.route, 'radio', 'incoming-1', 'hello')
        for other in (Route('author-B', 1, 2, 'public-key-A'), Route('author-A', 1, 2, 'public-key-B'), Route('author-A', 3, 2, 'public-key-A')):
            self.assertEqual(self.store.pending(other, 'radio'), [])
        self.assertFalse(self.store.enqueue(self.route, 'radio', 'incoming-1', 'hello'))

    def test_source_types_have_encrypted_independent_queues_and_legacy_private_keys(self):
        """Preserve existing private queues while isolating equal IDs used by other source types."""
        import hashlib
        import json
        legacy = dict(author_id='author-A', radio_id=1, peer_id=2, peer_key='public-key-A')
        self.assertEqual(self.route.key, hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest())
        forum = Route('author-A', 1, 2, 'public-key-A', 'forum', 'group-A')
        blog = Route('author-A', 1, 2, 'public-key-A', 'blog', 'group-A')
        for route, text in ((self.route, 'private secret'), (forum, 'forum secret'), (blog, 'blog secret')):
            self.store.enqueue(route, 'radio', 'same-message-id', text)
        self.assertEqual(len({self.route.key, forum.key, blog.key}), 3)
        restored = RouteStore(self.path, self.profile.path)
        for route, text in ((self.route, 'private secret'), (forum, 'forum secret'), (blog, 'blog secret')):
            self.assertEqual([row['text'] for row in restored.pending(route, 'radio')], [text])
            self.assertNotIn(text.encode(), self.path.read_bytes())

    def test_interrupted_radio_handoff_is_not_silently_retried(self):
        """Unknown radio results survive a restart as uncertain rather than ready-to-send."""
        self.store.enqueue(self.route, 'radio', 'incoming-1', 'hello')
        item = self.store.pending(self.route, 'radio')[0]
        self.store.transition(self.route, item['operation'], 'handoff')
        restored = RouteStore(self.path, self.profile.path)
        restored.recover()
        self.assertEqual(restored.pending(self.route, 'radio'), [])
        self.assertEqual(restored.routes[self.route.key]['queue'][0]['state'], 'uncertain')

    def test_tamper_is_rejected_without_overwriting_file(self):
        """Authenticated storage corruption must fail closed and preserve the damaged evidence."""
        self.store.enqueue(self.route, 'briar', 'incoming-1', 'hello')
        raw = bytearray(self.path.read_bytes())
        raw[-1] ^= 1
        self.path.write_bytes(raw)
        with self.assertRaises(secure_config.ConfigError):
            RouteStore(self.path, self.profile.path)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_wipe_is_terminal_and_scoped(self):
        """Wipe removes the owned profile while leaving neighboring files untouched."""
        neighbor = Path(self.temp.name) / 'unrelated.txt'
        neighbor.write_text('keep')
        self.profile.wipe()
        self.assertFalse(self.profile.directory.exists())
        self.assertEqual(neighbor.read_text(), 'keep')
        with self.assertRaises(RuntimeError):
            self.profile.save()


if __name__ == '__main__':
    unittest.main()
