"""Verify early BLE discovery delivery, deduplication and late-radio retention."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import radio_ble_discovery as discovery


class ProgressiveBluetoothTests(unittest.IsolatedAsyncioTestCase):
    """Exercise discovery timing with inert advertisements rather than real adapters."""

    async def test_early_result_precedes_completion_and_late_radio_is_retained(self):
        """An early radio appears once and does not terminate the collection window."""
        callback = None
        early, release = asyncio.Event(), asyncio.Event()
        observed = []

        class Scanner:
            """Expose only the async scanner lifecycle used by the application."""

            def __init__(self, detection_callback):
                """Capture the adapter's actual advertisement callback."""
                nonlocal callback
                callback = detection_callback

            async def __aenter__(self):
                """Deliver duplicate early advertisements before the scan can finish."""
                device = SimpleNamespace(address='AA:00:00:00:00:01', name='Meshtastic_one')
                adv = SimpleNamespace(local_name='Meshtastic_one', service_uuids=[discovery.SERVICE_UUID])
                callback(device, adv)
                callback(device, adv)
                early.set()
                return self

            async def __aexit__(self, *args):
                """End the inert scan without additional events."""

        async def wait_window(seconds):
            """Hold completion until the test has inspected the first callback."""
            await release.wait()
            callback(SimpleNamespace(address='AA:00:00:00:00:02', name='custom'),
                     SimpleNamespace(local_name='custom', service_uuids=[discovery.SERVICE_UUID]))

        with patch('bleak.BleakScanner', Scanner), patch.object(discovery.asyncio, 'sleep', wait_window):
            task = asyncio.create_task(discovery.scan(on_found=observed.append))
            await early.wait()
            self.assertFalse(task.done())
            self.assertEqual(len(observed), 1)
            release.set()
            rows = await task
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(observed), 2)
