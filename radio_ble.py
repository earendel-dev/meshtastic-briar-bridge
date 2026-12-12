"""Own Meshtastic BLE discovery, Windows pairing and failed-constructor cleanup."""
import contextlib
import asyncio
from concurrent.futures import CancelledError
import logging
import sys
import threading
from meshtastic.ble_interface import BLEClient, BLEInterface
from bleak import BleakScanner
from radio_tcp import HeartbeatMixin


class BoundedBLEClient(BLEClient):
    """Bound native waits and cancel pending operations before stopping their event loop."""

    def __init__(self, *args, **kwargs):
        """Retain SDK compatibility while owning an idempotent loop shutdown boundary."""
        self._closing = False
        self._close_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def async_await(self, coroutine, timeout=None):
        """Wake synchronous SDK callers when an operation times out or shutdown cancels it."""
        if not self._eventLoop.is_running():
            coroutine.close()
            raise ConnectionError('Bluetooth worker stopped')
        future = self.async_run(coroutine)
        try:
            return future.result(timeout=timeout or 45)
        except TimeoutError:
            future.cancel()
            raise TimeoutError('Bluetooth operation timed out') from None
        except CancelledError:
            if self._closing:
                return b''
            raise

    def disconnect(self, **kwargs):
        """Release GATT before disposing the loop, including partial SDK construction."""
        if hasattr(self, 'bleak_client') and self._eventLoop.is_running():
            return self.async_await(self.bleak_client.disconnect(**kwargs), timeout=10)

    async def _cancel_pending(self):
        """Settle cancelled tasks so synchronous receive workers cannot wait forever."""
        pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in pending:
            task.cancel()
        if pending:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=3)

    def close(self):
        """Stop the owned loop once after propagating cancellation to pending readers."""
        with self._close_lock:
            if self._eventLoop.is_closed() or not self._eventThread.is_alive():
                return
            self._closing = True
            if self._eventThread is threading.current_thread():
                raise RuntimeError('Bluetooth loop cannot join itself')
            future = self.async_run(self._cancel_pending())
            with contextlib.suppress(Exception):
                future.result(timeout=5)
            self._eventLoop.call_soon_threadsafe(self._eventLoop.stop)
            self._eventThread.join(timeout=5)
            if self._eventThread.is_alive():
                logging.getLogger(__name__).warning('Bluetooth worker did not stop within its shutdown deadline')


async def windows_pairing_state(device):
    """Read the current bond state without attempting an unattended PIN ceremony."""
    from winrt.windows.devices.bluetooth import BluetoothLEDevice
    native = await BluetoothLEDevice.from_bluetooth_address_async(int(device.address.replace(':', '').replace('-', ''), 16))
    if native is None:
        raise ConnectionError('Bluetooth device unavailable')
    try:
        return native.device_information.pairing.is_paired
    finally:
        native.close()


class RadioBLEInterface(HeartbeatMixin, BLEInterface):
    """Keep SDK framing while owning every native resource through failed startup."""

    def __init__(self, address, **kwargs):
        """Release receive and asyncio workers if native initialization fails."""
        self._ble_client = None
        self._exit_handler = lambda: None
        try:
            super().__init__(address, **kwargs)
        except Exception:
            with contextlib.suppress(Exception):
                self.close()
            self._want_receive = False
            receiver = getattr(self, '_receiveThread', None)
            if receiver is not None and receiver is not threading.current_thread():
                receiver.join(timeout=2)
            self._release_ble_client()
            raise

    def connect(self, address=None):
        """Use a fresh BLEDevice directly and avoid a redundant post-connect scan."""
        client = BoundedBLEClient()
        self._ble_client = client
        try:
            device = client.async_await(BleakScanner.find_device_by_address(address, timeout=10))
            if device is None:
                raise ConnectionError('Bluetooth device not found')
            pairing_ready = True
            if sys.platform == 'win32':
                pairing_ready = client.async_await(windows_pairing_state(device))
            from bleak import BleakClient
            options = dict(timeout=30)
            if sys.platform == 'win32':
                options['winrt'] = dict(use_cached_services=False)
            client.bleak_client = BleakClient(device, disconnected_callback=self._ble_disconnected, **options)
            try:
                client.connect()
            except Exception as error:
                if not pairing_ready:
                    raise ValueError('Pair radio in Windows Bluetooth settings') from error
                raise
            return client
        except Exception:
            self._release_ble_client()
            raise

    def _ble_disconnected(self, _client):
        """Mark link loss on the BLE loop without synchronously joining that same loop."""
        self._want_receive = False
        self._wantExit = True
        self.isConnected.clear()
        self._disconnected()

    def _release_ble_client(self):
        """Stop a native worker that has not yet transferred to SDK ownership."""
        client, self._ble_client = self._ble_client, None
        if client is not None:
            if hasattr(client, 'bleak_client'):
                with contextlib.suppress(Exception):
                    client.disconnect()
            with contextlib.suppress(Exception):
                client.close()

    def close(self):
        """Clean partial SDK startup too, and join receive work after cancelling native I/O."""
        receiver = getattr(self, '_receiveThread', None)
        self._want_receive = False
        try:
            super().close()
        except Exception:
            logging.getLogger(__name__).warning('Bluetooth SDK teardown failed; native cleanup continued')
        finally:
            self._release_ble_client()
            self.client = None
            if receiver is not None and receiver is not threading.current_thread():
                receiver.join(timeout=5)
            self._receiveThread = None
