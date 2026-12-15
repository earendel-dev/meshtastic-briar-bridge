"""Verify encrypted restart recovery and conservative non-idempotent crash boundaries."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from meshtastic.protobuf import channel_pb2
import secure_config
from public_bridge import PublicBridge, channel_rows


class Crash(BaseException):
    """Simulate process loss after an external submission without running cleanup."""


class PublicJournalTests(unittest.IsolatedAsyncioTestCase):
    """Use real protected files and actual route admission/draining with inert senders."""
    async def asyncSetUp(self):
        """Create a new isolated encrypted profile; never open a real account or radio."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.profile = Path(self.temporary.name) / 'profile.config'
        self.storage = self.profile.with_name('public.seen')
        secure_config.write(self.profile, {'fixture': True})
        self.addCleanup(secure_config.forget, self.profile)
        channel = channel_pb2.Channel(index=1, role=2)
        channel.settings.name = 'Mesh0042'
        channel.settings.psk = b'k' * 32
        self.interface = SimpleNamespace(localNode=SimpleNamespace(channels=[channel]))
        self.radio = dict(connected=True, radio_id=10, channels=channel_rows(self.interface))
        self.options = dict(enabled=True, source='forum-A', channel=1, mode='automatic')

    async def state(self):
        """Expose mutable device identity so replacement behavior is observable."""
        return self.radio

    async def route(self, radio=None, chat=None, retain=True):
        """Load a new route owner from the exact same encrypted state file."""
        route = PublicBridge('Briar', radio or AsyncMock(), chat or AsyncMock(), self.state)
        route.open_storage(self.storage, self.profile, retain_queue=retain)
        await route.configure(self.options)
        return route

    async def test_queued_text_restores_only_in_its_original_radio_channel_scope(self):
        """Power loss retains unsent work but another local radio cannot inherit it."""
        first = await self.route()
        first.chat('one', 'author-A', 'Alice', 'sensitive queue text', source='forum-A')
        self.assertNotIn(b'sensitive queue text', self.storage.read_bytes())
        old_scope = first.scope
        self.radio['radio_id'] = 99
        send = AsyncMock()
        restored = await self.route(radio=send)
        self.assertEqual(len(restored.queues[old_scope]), 1)
        self.assertEqual(len(restored.queues[restored.scope]), 0)
        await restored.tick()
        send.assert_not_called()
        self.radio['radio_id'] = 10
        restored = await self.route(radio=send)
        restored.last_radio = -100
        await restored.tick()
        send.assert_awaited_once()
        final = await self.route()
        self.assertEqual(sum(map(len, final.queues.values())), 0)

    async def test_crash_during_radio_submission_is_never_retried_after_restart(self):
        """The journal commits uncertainty before the external RF boundary is invoked."""
        async def handoff(*args):
            """Crash at the ambiguous SDK acceptance boundary."""
            raise Crash()
        first = await self.route(radio=handoff)
        first.chat('one', 'author-A', 'Alice', 'not twice', source='forum-A')
        first.last_radio = -100
        with self.assertRaises(Crash):
            await first.tick()
        send = AsyncMock()
        restored = await self.route(radio=send)
        restored.last_radio = -100
        await restored.tick()
        send.assert_not_called()
        self.assertEqual(restored.queues[restored.scope][0]['state'], 'uncertain')

    async def test_public_queue_survives_adding_changing_and_removing_the_profile_password(self):
        """Apply each version of profile protection to the actual durable public queue."""
        route = await self.route()
        self.assertTrue(route.chat('password-test', 'author-A', 'Alice', 'retained forum post', source='forum-A'))
        password = 'fixture password for this journal'
        rotated = 'second fixture password for this journal'
        secure_config.change_password(self.profile, password)
        self.assertTrue(self.storage.read_bytes().startswith(secure_config.DATA_MAGIC))
        secure_config.forget(self.profile)
        with self.assertRaises(secure_config.PasswordRequired):
            await self.route()
        secure_config.unlock(self.profile, password)
        secure_config.change_password(self.profile, rotated, current_password=password)
        secure_config.forget(self.profile)
        secure_config.unlock(self.profile, rotated)
        self.assertEqual((await self.route()).review()[0]['preview'], 'Alice: retained forum post')
        secure_config.change_password(self.profile, None, current_password=rotated)
        self.assertTrue(self.storage.read_bytes().startswith(secure_config.MAGIC))
        self.assertEqual((await self.route()).review()[0]['preview'], 'Alice: retained forum post')

    async def test_unlock_upgrades_a_legacy_password_profile_queue_in_place(self):
        """Recover a DPAPI-only journal left by a prior release or interruption."""
        route = await self.route()
        self.assertTrue(route.chat('old-queue', 'author-A', 'Alice', 'older saved post', source='forum-A'))
        original = self.storage.read_bytes()
        password = 'fixture password for legacy queue'
        secure_config.change_password(self.profile, password)
        self.storage.write_bytes(original)
        secure_config.forget(self.profile)
        secure_config.unlock(self.profile, password)
        self.assertTrue(self.storage.read_bytes().startswith(secure_config.DATA_MAGIC))
        self.assertEqual((await self.route()).review()[0]['preview'], 'Alice: older saved post')

    async def test_block_removal_persists_and_unblock_does_not_restore_original_rows(self):
        """A blocked source loses previously queued work even across a protected restart."""
        first = await self.route()
        self.assertTrue(first.chat('one', 'author-A', 'Alice', 'queued', source='forum-A'))
        first.blocked = lambda author: author == 'author-A'
        first.retire_blocked()
        self.assertEqual(first.review()[0]['state'], 'blocked')
        restored = await self.route()
        self.assertEqual(restored.review(), [])
        self.assertFalse(restored.chat('one', 'author-A', 'Alice', 'queued', source='forum-A'))
        self.assertTrue(restored.chat('two', 'author-A', 'Alice', 'new', source='forum-A'))
        await restored.tick()
        restored.send_radio.assert_awaited_once()

    async def test_crash_during_chat_submission_is_also_not_automatically_replayed(self):
        """A partially completed BLE broadcast cannot become a second fresh public packet."""
        async def handoff(*args):
            """Simulate loss after a native chat write may already have succeeded."""
            raise Crash()
        first = await self.route(chat=handoff)
        first.radio(dict(id=1, to=0xffffffff, channel=1, decoded=dict(portnum=1, text='remote'), **{'from': 20}))
        with self.assertRaises(Crash):
            await first.tick()
        send = AsyncMock()
        restored = await self.route(chat=send)
        await restored.tick()
        send.assert_not_called()

    async def test_journal_error_preserves_review_and_retries_only_before_handoff(self):
        """A failed save cannot imply handoff or silently remove an uncertain row."""
        from public_queue_store import save

        route = await self.route()
        self.assertTrue(route.radio(dict(id=1, to=0xffffffff, channel=1,
            decoded=dict(portnum=1, text='queued'), **{'from': 20})))
        with patch('public_queue_store.save', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                await route.tick()
        route.send_chat.assert_not_called()
        self.assertEqual(route.review()[0]['state'], 'queued')

        def fail_after_send(*args):
            """Allow the pre-handoff write and fail the attempted removal."""
            if route.send_chat.await_count:
                raise OSError('disk unavailable')
            return save(*args)

        with patch('public_queue_store.save', side_effect=fail_after_send):
            with self.assertRaises(OSError):
                await route.tick()
        self.assertEqual(route.review()[0]['state'], 'uncertain')
        await route.tick()
        route.send_chat.assert_awaited_once()
        restored = await self.route()
        self.assertEqual(restored.review()[0]['state'], 'uncertain')

    async def test_legacy_seen_ids_migrate_and_memory_only_mode_retains_no_text(self):
        """Legacy profiles remain readable, and explicitly non-retaining clients keep RAM semantics."""
        token = 'a' * 24
        secure_config.write(self.storage, dict(version=1, seen=[token]), profile=self.profile)
        first = await self.route(retain=False)
        self.assertIn(token, first.seen)
        first.chat('one', 'author-A', 'Alice', 'RAM text', source='forum-A')
        restored = await self.route(retain=False)
        self.assertEqual(sum(map(len, restored.queues.values())), 0)
        values, protected = secure_config.read(self.storage, profile=self.profile)
        self.assertTrue(protected)
        self.assertNotIn('queues', values)


if __name__ == '__main__':
    unittest.main()
