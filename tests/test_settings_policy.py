"""Check transport permission commits and rollback without changing desktop or network state."""
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from gui.worker import EngineWorker
from app_preferences import AppPreferences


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
        self.worker.engine = SimpleNamespace(
            backend=SimpleNamespace(request=AsyncMock(return_value={})),
            tor=SimpleNamespace(set_allowed=AsyncMock()))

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

    async def test_invalid_channel_value_never_reaches_native_backend(self):
        """A string that looks like a boolean cannot accidentally grant transport access."""
        values = dict(self.profile.values, bluetooth='false')
        with self.assertRaises(ValueError):
            await self.worker._apply(values)
        self.worker.engine.backend.request.assert_not_awaited()
        self.worker.engine.tor.set_allowed.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
