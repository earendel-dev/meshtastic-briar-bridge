"""Two application processes exercise guarded configuration and service IPC without RF."""
from __future__ import annotations
import argparse
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import channel_pb2, mesh_pb2
from pubsub import pub
from bridge_supervision import FRAME
from public_bridge import channel_rows
from radio_shared import open_shared


class InertRadio(MeshInterface):
    """Own a separate saved channel image and never construct a physical SDK transport."""
    def __init__(self):
        """Provide cached identities, real channel protobufs and a connected fixture."""
        self.myInfo = SimpleNamespace(my_node_num=10)
        self.metadata = SimpleNamespace(firmware_version='2.8.2')
        self.nodesByNum = {20: {'user': {'publicKey': base64.b64encode(b'k' * 32).decode()}}}
        self.nodes = {}
        self.isConnected = threading.Event()
        self.isConnected.set()
        self._wantExit = False
        self.sent, self.writes, self.saved = [], [], []
        self.closed = 0
        for index in range(4):
            channel = channel_pb2.Channel(index=index, role=1 if index == 0 else 2 if index < 3 else 0)
            if channel.role:
                channel.settings.name = 'Main' if index == 0 else f'Mesh{index}'
                channel.settings.psk = bytes([index + 1]) * 32
            self.saved.append(channel)
        self.localNode = SimpleNamespace(channels=deepcopy(self.saved), nodeNum=10,
            writeChannel=self.write, requestChannels=self.read)

    def write(self, index):
        """Commit only the explicitly selected slot to the independent device image."""
        self.writes.append(index)
        self.saved[index].CopyFrom(self.localNode.channels[index])

    def read(self):
        """Replace the SDK cache with readback from the saved device image."""
        self.localNode.channels = deepcopy(self.saved)

    def sendData(self, data, **options):
        """Record binary handoffs at the final physical-owner boundary without RF."""
        self.sent.append((data, options))
        return mesh_pb2.MeshPacket(id=len(self.sent))

    def close(self):
        """Count final cleanup and invalidate the inert transport."""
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
import json, queue, sys
from pubsub import pub
from bridge_supervision import RemoteHeartbeat
from radio_shared import open_shared
from public_bridge import channel_rows

def forbidden():
    raise AssertionError('The second application opened another physical SDK')

radio = open_shared(json.loads(sys.stdin.readline()), forbidden)
now = [0]
service = RemoteHeartbeat('Briar', dict(heartbeat=True, target=20, interval=1800),
    clock=lambda: now[0], wall=lambda: 1000 + now[0])
inbox = queue.Queue(maxsize=64)

def packet_received(packet, interface=None):
    if interface is radio:
        inbox.put_nowait(packet)

pub.subscribe(packet_received, 'meshtastic.receive')
print(json.dumps(dict(ready=radio.isConnected.is_set())), flush=True)
try:
    for line in sys.stdin:
        command = json.loads(line)
        try:
            action = command['action']
            if action == 'configure':
                value = radio.configure_secondary(command['operation'], command['radio'],
                    command.get('index', -1), command.get('fingerprint', ''), command.get('name', ''))
            elif action == 'tick':
                now[0] = command['time']
                for unused in range(command.get('packets', 0)):
                    service.receive(inbox.get(timeout=5))
                service.tick(radio)
                value = dict(service.snapshot(), nonce=service.pending)
            elif action == 'bad_scope':
                radio.send_guarded('sendData', (b'forbidden',),
                    dict(destinationId=20, portNum=256, pkiEncrypted=True, publicKey=b'n' * 32),
                    lambda: True, private_scope=(10, 20, b'n' * 32))
                raise AssertionError('A replaced recipient key reached the SDK')
            elif action == 'close':
                radio.close()
                print(json.dumps(dict(closed=True)), flush=True)
                break
            else:
                raise ValueError('Unknown fixture operation')
            print(json.dumps(dict(value=value)), flush=True)
        except (ValueError, ConnectionError) as error:
            print(json.dumps(dict(error=str(error))), flush=True)
finally:
    pub.unsubscribe(packet_received, 'meshtastic.receive')
    radio.close()
'''


def main(client_root):
    """Verify real authenticated pipes, readback, PKI scope, service filtering and leases."""
    if os.name != 'nt':
        raise RuntimeError('This acceptance requires Windows named pipes')
    if not __debug__:
        raise RuntimeError('Assertions are required for this acceptance check')
    with tempfile.TemporaryDirectory(prefix='supervision-ipc-') as directory:
        previous = os.environ['LOCALAPPDATA']
        os.environ['LOCALAPPDATA'] = directory
        process = radio = None
        interface = InertRadio()
        selection = dict(kind='serial', address=f'INERT-SUPERVISION-{os.getpid()}')
        try:
            radio = open_shared(selection, lambda: interface)
            environment = dict(os.environ, PYTHONPATH=str(client_root), PYTHONIOENCODING='utf-8')
            process = subprocess.Popen([sys.executable, '-P', '-u', '-c', CHILD, str(client_root)],
                cwd=client_root, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=environment)

            def command(value):
                """Drive the other product over stdin, preserving readable bounded output."""
                process.stdin.write(json.dumps(value) + '\n')
                process.stdin.flush()
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError('Child failed: ' + process.stderr.read()[-2000:])
                return json.loads(line)

            assert command(selection) == dict(ready=True)
            original = [ch.SerializeToString() for ch in interface.saved]
            fingerprint = next(row['fingerprint'] for row in channel_rows(interface) if row['index'] == 1)
            for changes in (dict(radio=99), dict(fingerprint='changed')):
                value = dict(action='configure', operation='delete', radio=10, index=1, fingerprint=fingerprint)
                value.update(changes)
                assert 'error' in command(value)
            assert not interface.writes
            result = command(dict(action='configure', operation='delete', radio=10, index=1, fingerprint=fingerprint))
            assert 'value' in result and interface.saved[1].role == 0
            result = command(dict(action='configure', operation='create', radio=10, name='Mesh0042'))
            assert 'value' in result and interface.saved[1].settings.name == 'Mesh0042'
            assert interface.writes == [1, 1]
            assert all(interface.saved[index].SerializeToString() == original[index] for index in (0, 2, 3))
            assert 'error' in command(dict(action='bad_scope')) and not interface.sent
            assert command(dict(action='tick', time=0))['value']['requests'] == 0
            result = command(dict(action='tick', time=1800))['value']
            assert result['requests'] == 1 and len(interface.sent) == 1
            payload, options = interface.sent[0]
            assert FRAME.unpack(payload) == (b'MBH1', 1, 2, result['nonce'])
            assert len(payload) == 14 and options['portNum'] == 256 and options['destinationId'] == 20
            assert options['pkiEncrypted'] is True and options['wantAck'] is False

            def publish(kind, nonce):
                """Inject a received service packet at the real SDK owner's event boundary."""
                packet = dict(to=10, pkiEncrypted=True, decoded=dict(portnum=256,
                    payload=FRAME.pack(b'MBH1', kind, 2, nonce)))
                packet['from'] = 20
                pub.sendMessage('meshtastic.receive', packet=packet, interface=interface)

            publish(2, result['nonce'] ^ 1)
            assert command(dict(action='tick', time=1801, packets=1))['value']['last_pong'] is None
            publish(2, result['nonce'])
            assert command(dict(action='tick', time=1802, packets=1))['value']['last_pong'] == 2802
            assert len(interface.sent) == 1
            publish(1, 42)
            assert command(dict(action='tick', time=1803, packets=1))['value']['responses'] == 1
            assert FRAME.unpack(interface.sent[-1][0]) == (b'MBH1', 2, 2, 42)
            publish(1, 42)
            publish(1, 43)
            publish(2, 42)
            assert command(dict(action='tick', time=1804, packets=3))['value']['responses'] == 1
            assert len(interface.sent) == 2
            assert command(dict(action='close')) == dict(closed=True)
            process.wait(10)
            assert process.returncode == 0 and interface.closed == 0
            assert radio.isConnected.is_set()
            radio.close()
            radio = None
            deadline = time.monotonic() + 5
            while not interface.closed and time.monotonic() < deadline:
                time.sleep(.02)
            assert interface.closed == 1
            print(json.dumps(dict(processes=2, sdk_owners=1, exact_channel_readback=True,
                unrelated_channels_preserved=True, replaced_key_rejected=True,
                binary_service_roundtrip=True, stale_nonce_rejected=True, no_pong_loop=True,
                duplicate_ping_throttled=True, independent_release=True, physical_rf=False)))
        finally:
            if radio:
                radio.close()
            if process:
                if process.poll() is None:
                    process.kill()
                    process.wait(10)
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()
            os.environ['LOCALAPPDATA'] = previous


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client-root', type=Path, default=ROOT)
    main(parser.parse_args().client_root.resolve())
