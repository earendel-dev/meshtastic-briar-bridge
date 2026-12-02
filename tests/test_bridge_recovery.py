"""Exercise protected restart intent, identity refusal and Stop during a suspended probe."""
import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
import importlib.util
import secure_config
from bridge_supervision import radio_snapshot
from test_bridge_supervision import Radio

IS_BRIAR = importlib.util.find_spec('bridge_engine') is not None


class RadioAdapter:
    """Wrap an inert real-protobuf cache without any native hardware interface."""
    def __init__(self, radio):
        """Retain one simulated device and its exact passive cache."""
        self.radio = radio

    def snapshot(self):
        """Return the same production snapshot used by both app startup guards."""
        return radio_snapshot(self.radio)

    def close_transport(self, failed=False):
        """Close only this inert connection, never reset a radio or transmit."""
        self.radio.isConnected.clear()

    def close(self):
        """Release the simulated endpoint at test teardown."""
        self.close_transport()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    """Keep actual protected profiles and restoration decisions; replace RF/native boundaries."""
    async def asyncSetUp(self):
        """Record a previously running route in an owned temporary profile."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.radio = Radio()
        self.state = radio_snapshot(self.radio)
        self.selection = dict(kind='serial', **({'address': 'COM5'} if IS_BRIAR else {'target': 'COM5'}))
        self.proof = dict(selection=self.selection, radio_id=10, peer=20,
            peer_key=self.state['nodes'][0]['key'], channel=-1, channel_fingerprint='')
        self.engines = []
        if IS_BRIAR:
            from app_profile import AppProfile
            from bridge_engine import BridgeEngine
            from route_store import Route
            self.profile = AppProfile(Path(self.temp.name) / 'profile')
            self.profile.load()
            self.engine = BridgeEngine(Path(__file__).resolve().parents[1], self.profile, lambda value: None, lambda *args: None)
            self.engine.radio = RadioAdapter(self.radio)
            self.engine._selection = deepcopy(self.selection)
            self.engine._active_radio_profile = deepcopy(self.proof)
            self.engine.route = Route('author-A', 10, 20, self.proof['peer_key'])
            self.engine.active = True
            await self.engine._persist_resume(True)
            self.engine.active = False
        else:
            from gui.core.desktop import DesktopSession
            from gui.core.session import EngineConfig
            self.profile = Path(self.temp.name) / 'profile.config'
            secure_config.write(self.profile, {})
            cfg = EngineConfig(config_path=str(self.profile), transport=self.selection, chat_target=dict(kind='dm', node=20),
                private_peer='a' * 16, bitchat_peer='a' * 16, bitchat_key=b'a' * 32, radio_expectation=self.proof)
            self.engine = DesktopSession(cfg)
            self.engine.mesh = SimpleNamespace(interface=self.radio)
            await self.engine._persist_resume(True, cfg)
        self.engines.append(self.engine)

    async def asyncTearDown(self):
        """Release actual encrypted-profile keys and any component leases without RF."""
        for engine in self.engines:
            if IS_BRIAR:
                await engine.close()
            else:
                engine._updater.release_assets()
        if IS_BRIAR:
            self.profile.close()
        else:
            secure_config.forget(self.profile)

    def restored(self):
        """Construct a new owner from the saved profile, simulating a process restart."""
        if IS_BRIAR:
            from bridge_engine import BridgeEngine
            value = BridgeEngine(Path(__file__).resolve().parents[1], self.profile, lambda value: None, lambda *args: None)
            value.radio = RadioAdapter(self.radio)
            value._selection = deepcopy(self.selection)
            value._native_available = True
            value.contacts = [dict(author=dict(id='author-A'))]
            value.configure_modes = AsyncMock()
        else:
            from gui.core.desktop import DesktopSession
            from gui.core.session import EngineConfig
            values, protected = secure_config.read(self.profile)
            self.assertTrue(protected)
            value = DesktopSession(EngineConfig(config_path=str(self.profile), autonomy=values['autonomy']))
            value.ble = SimpleNamespace(bridge_blocked=lambda peer: False)
            value.radio_setup = AsyncMock(return_value=radio_snapshot(self.radio))
            value._begin_relay = AsyncMock()
        self.engines.append(value)
        return value

    async def run_restore(self, value):
        """Run the application's real restoration decision through its final start seam."""
        if IS_BRIAR:
            await value._restore_bridge_loop()
        else:
            await value._restore_relay_loop()

    async def test_saved_route_restores_exact_sources_and_configuration(self):
        """The original sender/recipient/keys survive restart without consulting display names."""
        value = self.restored()
        self.assertTrue(value._resume_pending)
        await self.run_restore(value)
        self.assertFalse(value._resume_pending)
        if IS_BRIAR:
            value.configure_modes.assert_awaited_once()
            args = value.configure_modes.await_args.args
            self.assertEqual(args[2][0:2], ['author-A', 20])
            self.assertEqual(args[2][-1], self.proof['peer_key'])
            self.assertTrue(args[3])
        else:
            value._begin_relay.assert_awaited_once()
            self.assertEqual(value.cfg.private_peer, 'a' * 16)
            self.assertEqual(value.cfg.radio_expectation['radio_id'], 10)
            self.assertEqual(value.cfg.radio_expectation['peer_key'], self.proof['peer_key'])
        self.assertEqual(self.radio.sent, [])

    async def test_auto_start_works_with_connection_recovery_off(self):
        """The launch checkbox alone authorizes the last validated running route."""
        value = self.restored()
        await value.configure_supervision(dict(value.supervisor.value, watchdog=False))
        await asyncio.wait_for(self.run_restore(value), 2)
        (value.configure_modes if IS_BRIAR else value._begin_relay).assert_awaited_once()
        self.assertFalse(value._resume_pending)
        self.assertEqual(self.radio.sent, [])

    async def test_cleared_auto_start_checkbox_survives_reopening(self):
        """Keep the saved route stopped when its launch permission is switched off."""
        value = self.restored()
        await value.configure_supervision(dict(value.supervisor.value, resume=False))
        reopened = self.restored()
        self.assertFalse(reopened._resume_pending)
        await self.run_restore(reopened)
        (reopened.configure_modes if IS_BRIAR else reopened._begin_relay).assert_not_called()

    async def test_replacement_local_radio_cannot_restore_or_fall_back(self):
        """A reused COM port cannot authorize the replacement board or another recipient."""
        self.radio.myInfo.my_node_num = 99
        value = self.restored()
        await self.run_restore(value)
        self.assertFalse(value._resume_pending)
        (value.configure_modes if IS_BRIAR else value._begin_relay).assert_not_called()
        self.assertEqual(self.radio.sent, [])

    async def test_stop_while_probe_waits_cancels_start_and_persists_stopped_intent(self):
        """Completing an old metadata read after Stop never resurrects forwarding."""
        value = self.restored()
        entered, release = asyncio.Event(), asyncio.Event()
        if IS_BRIAR:
            original = value.activate_radio_profile
            async def suspended(*args, **kwargs):
                """Suspend the activation before its state validation completes."""
                entered.set()
                await release.wait()
                return await original(*args, **kwargs)
            value.activate_radio_profile = suspended
        else:
            async def suspended(*args, **kwargs):
                """Suspend an inert SDK query after the operator requested restoration."""
                entered.set()
                await release.wait()
                return self.state
            value.radio_setup = suspended
        task = asyncio.create_task(self.run_restore(value))
        await asyncio.wait_for(entered.wait(), 2)
        if IS_BRIAR:
            await value.stop_bridge()
        else:
            value.request_stop()
        release.set()
        await asyncio.wait_for(task, 2)
        (value.configure_modes if IS_BRIAR else value._begin_relay).assert_not_called()
        if IS_BRIAR:
            saved = self.profile.values['autonomy']
        else:
            saved = secure_config.read(self.profile)[0]['autonomy']
        self.assertFalse(saved['was_running'])
        self.assertEqual(self.radio.sent, [])


if __name__ == '__main__':
    unittest.main()
