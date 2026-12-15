"""Check transport permission commits and rollback without changing desktop or network state."""
import asyncio
import copy
import unittest
from unittest.mock import AsyncMock, Mock

from gui.worker import EngineWorker
from app_preferences import AppPreferences
from briar_backend import BackendError


class ProfileFixture:
    """Keep an independent persisted snapshot to distinguish memory edits from commits."""

    def __init__(self):
        """Use the same saved defaults as a new application profile."""
        self.values = dict(lan=True, bluetooth=True, internet=True, tor_transport='auto',
            tor_bridges=[], tor_auto_update=True,
            preferences={name: False for name in AppPreferences.__dataclass_fields__})
        self.persisted = copy.deepcopy(self.values)
        self.fail_save = False

    def save(self):
        """Allow a deterministic disk failure before the persisted snapshot changes."""
        if self.fail_save:
            raise OSError('fixture write failure')
        self.persisted = copy.deepcopy(self.values)


class SettingsPolicyTests(unittest.IsolatedAsyncioTestCase):
    """Exercise native permission ordering and the profile commit boundary."""

    def setUp(self):
        """Construct a worker without starting its thread or accessing an actual account."""
        self.profile = ProfileFixture()
        self.worker = EngineWorker(None, self.profile)
        tor = Mock(allowed=True)

        async def set_allowed(value):
            """Expose the current permission without opening a connection."""
            tor.allowed = value

        tor.set_allowed = AsyncMock(side_effect=set_allowed)
        self.worker.engine = Mock(
            backend=Mock(request=AsyncMock(return_value={}), stop=AsyncMock()),
            tor=tor, _operation=asyncio.Lock())

    async def test_permissions_are_committed_only_after_native_application(self):
        """All three disabled channels are valid and reach the native policy endpoint."""
        values = copy.deepcopy(self.profile.values)
        values.update(lan=False, bluetooth=False, internet=False)
        await self.worker._apply(values)
        self.worker.engine.tor.set_allowed.assert_awaited_once_with(False)
        self.worker.engine.backend.request.assert_awaited_once_with('POST', 'bridge/transports',
            dict(lan=False, bluetooth=False, internet=False))
        self.assertEqual(self.profile.persisted, values)

    async def test_disk_failure_rolls_back_permissions_without_connecting_tor(self):
        """A failed save restores the previous policy; rollback grants no connection intent."""
        original = copy.deepcopy(self.profile.values)
        values = dict(original, internet=False)
        self.profile.fail_save = True
        with self.assertRaises(OSError):
            await self.worker._apply(values)
        self.assertEqual(self.profile.values, original)
        self.assertEqual(self.profile.persisted, original)
        self.assertEqual(self.worker.engine.tor.set_allowed.await_args_list[-1].args, (True,))
        self.assertEqual(self.worker.engine.backend.request.await_args_list[-1].args,
            ('POST', 'bridge/transports', dict(lan=True, bluetooth=True, internet=True)))

    async def test_internet_permission_opens_after_native_confirmation_and_save(self):
        """Pending transport settings must leave explicit Tor connect disabled."""
        engine = self.worker.engine
        self.profile.values['internet'] = self.profile.persisted['internet'] = engine.tor.allowed = False
        values = dict(self.profile.values, internet=True)
        native_pending, resume_native = asyncio.Event(), asyncio.Event()

        async def apply_native(*args):
            """Hold the settings request before its acknowledgment."""
            native_pending.set()
            await resume_native.wait()

        engine.backend.request.side_effect = apply_native
        apply = asyncio.create_task(self.worker._apply(values))
        await native_pending.wait()
        self.assertFalse(engine.tor.allowed)
        self.assertFalse(self.profile.persisted['internet'])
        resume_native.set()
        await apply
        self.assertTrue(engine.tor.allowed)
        self.assertTrue(self.profile.persisted['internet'])

    async def test_unconfirmed_native_rollback_stops_all_transports(self):
        """A busy or unavailable native policy endpoint must leave no partial grant active."""
        engine = self.worker.engine
        self.profile.values['internet'] = self.profile.persisted['internet'] = engine.tor.allowed = False
        self.profile.values['bluetooth'] = self.profile.persisted['bluetooth'] = False
        original = copy.deepcopy(self.profile.values)
        engine.backend.request.side_effect = BackendError('local_api_request_failed')
        with self.assertRaises(BackendError):
            await self.worker._apply(dict(original, bluetooth=True, internet=True))
        self.assertFalse(engine.tor.allowed)
        self.assertEqual(self.profile.values, original)
        self.assertEqual(engine.backend.request.await_count, 2)
        engine.backend.stop.assert_awaited_once()

    async def test_failed_native_policy_does_not_undo_concurrent_block(self):
        """Rollback only the settings involved in Apply, preserving an independent privacy edit."""
        engine = self.worker.engine
        engine.public_bridge = Mock()
        engine.route = None
        values = dict(self.profile.values, bluetooth=False)
        native_pending, resume_native = asyncio.Event(), asyncio.Event()

        async def apply_native(method, path, policy):
            """Fail the new Bluetooth policy after the block change is saved."""
            if not policy['bluetooth']:
                native_pending.set()
                await resume_native.wait()
                raise BackendError('local_api_request_failed')

        engine.backend.request.side_effect = apply_native
        pending = asyncio.create_task(self.worker._apply(values))
        await native_pending.wait()
        try:
            await self.worker._dispatch('block', ('author-A', True))
        finally:
            resume_native.set()
            with self.assertRaises(BackendError):
                await pending
        self.assertEqual(self.profile.values['blocked'], ['author-A'])
        self.assertEqual(self.profile.persisted['blocked'], ['author-A'])

    async def test_invalid_channel_value_never_reaches_native_backend(self):
        """A string that looks like a boolean cannot accidentally grant transport access."""
        values = dict(self.profile.values, bluetooth='false')
        with self.assertRaises(ValueError):
            await self.worker._apply(values)
        self.worker.engine.backend.request.assert_not_awaited()
        self.worker.engine.tor.set_allowed.assert_not_awaited()

    async def test_stop_cancels_start_waiting_for_other_settings_work(self):
        """A Start queued on the settings lock cannot restart the bridge after Stop."""
        engine = Mock(active=False, public_bridge=Mock(active=False), _resume_pending=False,
                      configure_modes=AsyncMock(), stop_bridge=AsyncMock())
        self.worker.engine = engine
        self.worker._settings_lock = asyncio.Lock()
        async with self.worker._settings_lock:
            start = asyncio.create_task(self.worker._execute('configure_modes', (False, {}, None, True)))
            await asyncio.sleep(0)
            self.assertIs(self.worker._bridge_start_task, start)
            result = await self.worker._execute('stop_bridge', ())
            self.assertFalse(result['active'])
            self.assertFalse((await start)['active'])
        engine.stop_bridge.assert_awaited_once()
        engine.configure_modes.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
