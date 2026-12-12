"""Verify BLE startup cleanup and avoid redundant scanning without real radio traffic."""
import unittest
import threading
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from radio_ble import RadioBLEInterface, BoundedBLEClient, windows_pairing_state


class BluetoothLifecycleTests(unittest.TestCase):
    """Exercise provisional worker ownership at the SDK constructor boundary."""

    def test_native_connect_failure_closes_provisional_client(self):
        """A GATT timeout must release the event loop even before SDK assignment."""
        interface = RadioBLEInterface.__new__(RadioBLEInterface)
        interface._ble_client = None
        client = MagicMock()
        client.async_await.return_value = SimpleNamespace(address='AA:00:00:00:00:01')
        client.connect.side_effect = TimeoutError()
        with patch('radio_ble.BoundedBLEClient', return_value=client), patch('radio_ble.sys.platform', 'fixture'), \
             patch('radio_ble.BleakScanner.find_device_by_address', new=MagicMock(return_value=None)), patch('bleak.BleakClient'):
            with self.assertRaises(TimeoutError):
                interface.connect('AA:00:00:00:00:01')
        client.disconnect.assert_called_once()
        client.close.assert_called_once()
        self.assertIsNone(interface._ble_client)

    def test_success_passes_fresh_device_without_second_discovery(self):
        """Keep scanner metadata and return immediately after GATT service discovery."""
        interface = RadioBLEInterface.__new__(RadioBLEInterface)
        interface._ble_client = None
        device = SimpleNamespace(address='AA:00:00:00:00:01')
        client = MagicMock()
        client.async_await.return_value = device
        with patch('radio_ble.BoundedBLEClient', return_value=client), patch('radio_ble.sys.platform', 'fixture'), \
             patch('radio_ble.BleakScanner.find_device_by_address', new=MagicMock(return_value=None)), patch('bleak.BleakClient') as native:
            self.assertIs(interface.connect(device.address), client)
        self.assertIs(native.call_args.args[0], device)
        client.connect.assert_called_once()
        client.discover.assert_not_called()
        interface._release_ble_client()

    def test_constructor_failure_stops_the_actual_sdk_receive_worker(self):
        """The SDK starts receiving before connect, so failure must join that worker."""
        before = {thread.ident for thread in threading.enumerate() if thread.name == 'BLEReceive'}
        with patch.object(RadioBLEInterface, 'connect', side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                RadioBLEInterface('AA:00:00:00:00:01', timeout=1)
        after = {thread.ident for thread in threading.enumerate() if thread.name == 'BLEReceive'}
        self.assertEqual(after, before)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows pairing boundary')
    def test_windows_pairing_state_read_does_not_attempt_an_unattended_pin_ceremony(self):
        """Checking an unpaired radio must not try a PIN, remove a bond or leak a handle."""
        native = MagicMock()
        native.device_information.pairing.is_paired = False
        native.device_information.pairing.pair_async = AsyncMock(return_value=SimpleNamespace(status=-1))
        api = SimpleNamespace(from_bluetooth_address_async=AsyncMock(return_value=native))
        with patch('winrt.windows.devices.bluetooth.BluetoothLEDevice', api):
            self.assertFalse(asyncio.run(windows_pairing_state(SimpleNamespace(address='AA:00:00:00:00:01'))))
        native.close.assert_called_once()
        native.device_information.pairing.pair_async.assert_not_called()
        native.device_information.pairing.unpair_async.assert_not_called()

    def test_failed_pairing_does_not_reject_a_radio_that_allows_unpaired_gatt(self):
        """Respect owner-configured no-PIN radios instead of requiring Windows bonding."""
        interface = RadioBLEInterface.__new__(RadioBLEInterface)
        interface._ble_client = None
        client = MagicMock()
        device = SimpleNamespace(address='AA:00:00:00:00:01')
        client.async_await.side_effect = [device, False]
        with patch('radio_ble.BoundedBLEClient', return_value=client), patch('radio_ble.sys.platform', 'win32'), \
             patch('radio_ble.BleakScanner.find_device_by_address', new=MagicMock(return_value=None)), \
             patch('radio_ble.windows_pairing_state', new=MagicMock(return_value=None)), patch('bleak.BleakClient'):
            self.assertIs(interface.connect(device.address), client)
        client.connect.assert_called_once()
        interface._release_ble_client()

    def test_loop_shutdown_wakes_a_synchronous_pending_receive(self):
        """Stopping the native loop must settle a reader Future instead of abandoning it."""
        client = BoundedBLEClient()
        entered = threading.Event()
        completed = threading.Event()
        failures = []

        async def pending():
            """Keep a receive operation pending until native shutdown cancels it."""
            entered.set()
            await asyncio.sleep(3600)

        def reader():
            """Represent the SDK receive worker blocked on the event-loop Future."""
            try:
                client.async_await(pending())
            except Exception as error:
                failures.append(type(error).__name__)
            finally:
                completed.set()

        worker = threading.Thread(target=reader)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            client.close()
            self.assertTrue(completed.wait(1))
            self.assertFalse(client._eventThread.is_alive())
            self.assertEqual(failures, [])
            client.close()
        finally:
            client.close()
            worker.join(2)

    def test_partial_sdk_constructor_keeps_its_original_error_and_stops_provisional_loop(self):
        """SDK failure after GATT assignment must not leak a client or mask the original error."""
        clients = []

        def partial(interface, *args, **kwargs):
            """Fail before the upstream constructor has registered its atexit callback."""
            client = BoundedBLEClient()
            clients.append(client)
            interface.client = interface._ble_client = client
            interface._want_receive = True
            interface._receiveThread = None
            interface.heartbeatTimer = None
            interface.noProto = True
            raise RuntimeError('fixture startup failure')

        with patch('radio_ble.BLEInterface.__init__', partial):
            with self.assertRaisesRegex(RuntimeError, 'fixture startup failure'):
                RadioBLEInterface('AA:00:00:00:00:01', timeout=1)
        self.assertFalse(clients[0]._eventThread.is_alive())
