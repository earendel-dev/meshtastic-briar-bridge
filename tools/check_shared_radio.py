"""Two real Windows processes share one inert SDK owner; no radio hardware or RF."""
from __future__ import annotations
import json
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch, PropertyMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import channel_pb2, mesh_pb2
from radio_shared import open_shared
from public_bridge import channel_rows


class InertRadio(MeshInterface):
    """Implement SDK boundaries without constructing a socket, scanner or serial port."""
    def __init__(self):
        """Create actual channel protobufs and an already-set connection event."""
        self.myInfo = SimpleNamespace(my_node_num=10)
        channel = channel_pb2.Channel(index=1, role=2)
        channel.settings.name = 'MeshChat'; channel.settings.psk = b'f' * 32
        self.localNode = SimpleNamespace(channels=[channel], nodeNum=10)
        self.nodesByNum, self.nodes = {}, {}
        self.isConnected = threading.Event(); self.isConnected.set()
        self._wantExit = False
        self.sent = []
        self.closed = 0

    def sendData(self, data, **kwargs):
        """Record the exact destination and channel chosen by the shared TX worker."""
        self.sent.append((data, kwargs))
        return mesh_pb2.MeshPacket(id=len(self.sent))

    def sendHeartbeat(self):
        """Retain the local liveness API without sending a PhoneAPI frame."""

    def close(self):
        """Count final-owner cleanup without touching any device."""
        self.closed += 1
        self._wantExit = True
        self.isConnected.clear()


CHILD = r'''
from pathlib import Path
import importlib
import sys
expected_root = Path(sys.argv[1]).resolve(strict=True)
for module_name in ('radio_shared', 'public_bridge', 'radio_ownership', 'bridge_supervision'):
    module_file = Path(importlib.import_module(module_name).__file__).resolve()
    if module_file != expected_root / (module_name + '.py'):
        raise RuntimeError(f'Wrong client module: {module_file} (expected root {expected_root})')
import json, sys
from radio_shared import open_shared
settings = json.loads(sys.stdin.readline())
from radio_ownership import active_selections, endpoint
assert any(endpoint(row) == endpoint(settings) for row in active_selections()), 'Other application owner is missing from discovery'
assert any(row['target'] == settings['address'] for row in active_selections()), 'Discovery changed the transport address spelling'
def forbidden():
    raise AssertionError('A second process attempted to open the physical SDK')
radio = open_shared(settings, forbidden)
print(json.dumps(dict(ready=radio.isConnected.is_set(), node=radio.myInfo.my_node_num)), flush=True)
for line in sys.stdin:
    command = json.loads(line)
    if command['action'] == 'send':
        options = dict(destinationId=command.get('recipient', 0xffffffff), channelIndex=1, portNum=1)
        if command.get('bridge_frame'):
            from public_bridge import channel_rows
            fingerprint = channel_rows(radio)[0]['fingerprint']
            result = radio.send_guarded('sendData', (command['text'].encode(),), options, lambda: True,
                ('public', 10, 1, fingerprint), relay_frame=True)
        else:
            result = radio.sendData(command['text'].encode(), **options)
        print(json.dumps(dict(id=result.id)), flush=True)
    elif command['action'] == 'heartbeat':
        radio.sendHeartbeat()
        print(json.dumps(dict(connected=radio.isConnected.is_set())), flush=True)
    elif command['action'] == 'close':
        radio.close(); print(json.dumps(dict(closed=True)), flush=True); break
'''


def check_parallel_transports(selection):
    """Open inert Wi-Fi and COM owners while Windows is waiting on the BLE SDK."""
    entered, resume = threading.Event(), threading.Event()
    ble, wifi, serial = InertRadio(), InertRadio(), InertRadio()
    endpoints = ((dict(kind='wifi', address='inert-radio.internal'), wifi),
                 (dict(kind='serial', address='COM146'), serial))
    proxies = []

    def slow_ble():
        """Pause Bluetooth construction until the other transports have opened."""
        entered.set()
        assert resume.wait(10), 'Fixture did not release Bluetooth startup'
        return ble

    def second_ble():
        """Fail if the second Bluetooth client ever invokes another SDK factory."""
        raise AssertionError('Two SDK owners opened the same endpoint')

    with ThreadPoolExecutor(max_workers=4) as executor:
        first = executor.submit(open_shared, selection, slow_ble)
        others = []
        try:
            assert entered.wait(3), 'Bluetooth SDK startup never began'
            second = executor.submit(open_shared, selection, second_ble)
            others = [executor.submit(open_shared, endpoint, lambda sdk=sdk: sdk)
                      for endpoint, sdk in endpoints]
            for pending in others:
                proxies.append(pending.result(5))
                assert proxies[-1].isConnected.is_set()
            assert not second.done(), 'Same-endpoint startup bypassed the owner lock'
            resume.set()
            for pending in (first, second):
                proxies.append(pending.result(5))
                assert proxies[-1].isConnected.is_set()
            assert proxies[-1]._address == proxies[-2]._address
        finally:
            resume.set()
            for proxy in proxies:
                proxy.close()

    deadline = time.monotonic() + 3
    while not all(sdk.closed for sdk in (ble, wifi, serial)) and time.monotonic() < deadline:
        time.sleep(.02)
    assert [sdk.closed for sdk in (ble, wifi, serial)] == [1, 1, 1]


def check_transport_shutdown(selection):
    """Keep a second owner from opening a transport during delayed native shutdown."""
    usb, replacement = InertRadio(), InertRadio()
    closing, resume, opening = threading.Event(), threading.Event(), threading.Event()
    original_close = usb.close

    def slow_close():
        """Keep the serial handle open briefly after the pipe is closed."""
        closing.set()
        assert resume.wait(8), 'Fixture did not release the serial handle'
        original_close()

    def open_replacement():
        """Allow replacement only after the preceding SDK handle was released."""
        opening.set()
        assert usb.closed == 1, 'Second SDK overlapped the first serial handle'
        return replacement

    usb.close = slow_close
    first = open_shared(selection, lambda: usb)
    with ThreadPoolExecutor(max_workers=2) as executor:
        close = executor.submit(first.close)
        try:
            assert closing.wait(3), 'The old owner did not start closing its SDK'
            assert not close.done(), 'Final lease was acknowledged before the SDK closed'
            next_owner = executor.submit(open_shared, selection, open_replacement)
            assert not opening.wait(.3), 'Closed pipe exposed a still-owned transport'
        finally:
            resume.set()
            close.result(5)
        second = next_owner.result(5)
    try:
        assert second.isConnected.is_set()
    finally:
        second.close()


def main(client_root=ROOT):
    """Prove shared ownership, origin deduplication and independent process release."""
    if os.name != 'nt':
        raise RuntimeError('Windows named-pipe acceptance requires Windows')
    if not __debug__:
        raise RuntimeError('Assertions are required for this acceptance check')
    with tempfile.TemporaryDirectory(prefix='shared-radio-') as temporary:
        previous = os.environ['LOCALAPPDATA']
        os.environ['LOCALAPPDATA'] = temporary
        interface = InertRadio()
        suffix = ':'.join(f'{byte:02X}' for byte in os.getpid().to_bytes(4, 'big'))
        selection = dict(kind='ble', address='F0:00:' + suffix)
        process = None
        radio = None
        try:
            check_parallel_transports(selection)
            check_transport_shutdown(dict(kind='serial', address='COM149'))
            failed = InertRadio()
            from secure_config import _atomic_write

            def fail_owner_metadata(path, data):
                """Inject a protected metadata write failure after ownership and pipe connection."""
                if path.suffix == '.owner':
                    raise OSError('Fixture owner metadata failure')
                return _atomic_write(path, data)

            with patch('secure_config._atomic_write', side_effect=fail_owner_metadata):
                try:
                    open_shared(selection, lambda: failed)
                except OSError:
                    pass
                else:
                    raise AssertionError('Owner metadata failure did not reach the caller')
            assert failed.closed == 1, 'Failed startup did not release the whole owner'
            radio = open_shared(selection, lambda: interface)
            import radio_ownership
            registered = radio_ownership.acquire(selection, lambda: (_ for _ in ()).throw(AssertionError('Second SDK')))
            try:
                with patch.object(type(registered), 'myInfo', new_callable=PropertyMock,
                        side_effect=AssertionError('GUI registry snapshot performed blocking IPC')):
                    assert radio_ownership.active_selections()
            finally:
                radio_ownership.release(registered)
            environment = dict(os.environ, PYTHONPATH=str(client_root), PYTHONIOENCODING='utf-8')
            process = subprocess.Popen([sys.executable, '-P', '-u', '-c', CHILD, str(client_root)],
                cwd=client_root, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=environment)
            def command(value):
                """Send bounded fixture commands through stdin, keeping credentials off argv."""
                process.stdin.write(json.dumps(value) + '\n'); process.stdin.flush()
                # Deadlines are enforced by the parent test process as well as IPC operations.
                result = process.stdout.readline()
                if not result:
                    raise RuntimeError('Shared-radio child failed: ' + process.stderr.read()[-1000:])
                return json.loads(result)
            assert command(selection) == dict(ready=True, node=10)
            fingerprint = channel_rows(interface)[0]['fingerprint']
            try:
                radio.send_guarded('sendData', (b'unsent fixture text',),
                    dict(destinationId=0xffffffff, channelIndex=0, portNum=1), lambda: True,
                    ('administrator', 10, 1, fingerprint))
            except ConnectionError:
                pass
            else:
                raise AssertionError('A scoped administrator message targeted another channel')
            assert not interface.sent, 'Channel mismatch reached the SDK'
            text = '[MB1:' + 'a' * 24 + ':1/1] [Bitchat] Alex: test'
            packet = radio.send_guarded('sendData', (text.encode(),),
                dict(destinationId=0xffffffff, channelIndex=1, portNum=1), lambda: True,
                ('public', 10, 1, channel_rows(interface)[0]['fingerprint']), relay_frame=True)
            assert command(dict(action='send', text=text, bridge_frame=True)) == dict(id=packet.id)
            assert len(interface.sent) == 1, 'Duplicate origin was retransmitted'
            assert interface.sent[0][0] == b'Alex: test', 'Internal origin was sent to the SDK'
            import radio_shared
            owner = next(value for value in radio_shared._owners.values() if value.interface is interface)
            waiting = open_shared(selection, lambda: (_ for _ in ()).throw(AssertionError('Second SDK')))
            permitted, complete = threading.Event(), threading.Event()
            permitted.set()
            errors = []
            fingerprint = channel_rows(interface)[0]['fingerprint']
            def guarded():
                """Queue a cancellable public frame while another process submits private text."""
                try:
                    waiting.send_guarded('sendData', (b'pending public text',),
                        dict(destinationId=0xffffffff, channelIndex=1, portNum=1), permitted.is_set,
                        ('public', 10, 1, fingerprint))
                except ConnectionError:
                    errors.append('revoked')
                finally:
                    complete.set()
            owner.last_public = time.monotonic()
            thread = threading.Thread(target=guarded)
            thread.start()
            deadline = time.monotonic() + 5
            while not owner.jobs.qsize() and time.monotonic() < deadline:
                time.sleep(.01)
            assert owner.jobs.qsize(), 'Public submission never reached shared queue'
            assert command(dict(action='send', text='private priority', recipient=20))['id'] == 2
            permitted.clear()
            deadline = time.monotonic() + 5
            while not owner.cancelled and time.monotonic() < deadline:
                time.sleep(.01)
            assert owner.cancelled, 'Stop did not reach the shared owner'
            assert time.monotonic() - owner.last_public < 15, 'Fixture exceeded the public pacing window'
            assert complete.wait(5) and errors == ['revoked']
            thread.join(5); waiting.close()
            assert len(interface.sent) == 2 and interface.sent[-1][1]['destinationId'] == 20
            radio.close(); radio = None
            assert interface.closed == 0, 'One process closed another process lease'
            assert command(dict(action='heartbeat'))['connected']
            assert command(dict(action='close'))['closed']
            process.wait(10)
            deadline = time.monotonic() + 3
            while not interface.closed and time.monotonic() < deadline:
                time.sleep(.02)
            assert interface.closed == 1
            print(json.dumps(dict(processes=2, sdk_owners=1, duplicate_rf_handoffs=0,
                private_priority=True, queued_public_cancellation=True,
                independent_release=True, startup_rollback=True, channel_scope_enforced=True,
                parallel_ble_wifi_serial=True, duplicate_endpoint_owner=False,
                replacement_waits_for_sdk_close=True,
                final_close_count=interface.closed, physical_rf=False)))
        finally:
            if radio:
                radio.close()
            if process:
                if process.poll() is None:
                    process.kill(); process.wait(10)
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()
            os.environ['LOCALAPPDATA'] = previous


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client-root', type=Path, default=ROOT)
    main(parser.parse_args().client_root.resolve())
