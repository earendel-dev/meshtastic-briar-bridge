"""Verify real PhoneAPI framing against local fixtures rather than accepting open TCP ports."""
import asyncio
import unittest
import ipaddress
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from meshtastic.protobuf import mesh_pb2
import radio_networks
from radio_search import NODELESS_CONFIG, START, probe_endpoint, search


def frame(message):
    """Encode one native FromRadio frame for the local protocol fixture."""
    body = message.SerializeToString()
    return START + len(body).to_bytes(2, 'big') + body


class RadioNetworkTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows system directory')
    def test_adapter_description_uses_system_powershell(self):
        """Keep executable resolution independent of writable search paths."""
        reply = SimpleNamespace(stdout=b'Fixture|Fixture adapter\n')
        with patch.dict(os.environ, {'PATH': r'C:\fixture', 'SystemRoot': r'C:\fixture'}), \
                patch.object(radio_networks.subprocess, 'run', return_value=reply) as run:
            self.assertEqual(radio_networks._iface_descriptions(), {'Fixture': 'Fixture adapter'})
        executable = Path(run.call_args.args[0][0])
        self.assertTrue(executable.is_absolute() and executable.is_file())
        self.assertEqual(executable.parts[-3:], ('WindowsPowerShell', 'v1.0', 'powershell.exe'))


class RadioSearchTests(unittest.IsolatedAsyncioTestCase):
    """Distinguish actual Meshtastic identity information from arbitrary listening services."""

    async def test_search_verifies_on_the_first_connection_without_a_bare_port_probe(self):
        """A single-client radio must receive PhoneAPI on the connection that first reaches it."""
        sessions = []

        async def radio(reader, writer):
            """Fail a TCP-only preflight so this regression detects the old two-connection scan."""
            try:
                await reader.readexactly(32)
                header = await reader.readexactly(4)
                await reader.readexactly(int.from_bytes(header[2:4], 'big'))
                sessions.append('protocol')
                info, own = mesh_pb2.FromRadio(), mesh_pb2.FromRadio()
                info.my_info.my_node_num = 0x1234b2c3
                own.node_info.num = 0x1234b2c3
                own.node_info.user.long_name = 'Fixture'
                writer.write(frame(info) + frame(own))
                await writer.drain()
            except asyncio.IncompleteReadError:
                sessions.append('short')
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(radio, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        original = asyncio.open_connection

        async def connect(host, requested):
            """Map the controlled subnet's PhoneAPI port to this test's ephemeral listener."""
            return await original(host, port if requested == 4403 else requested)

        found = []
        try:
            with patch('radio_search.connected_networks', return_value=[dict(ip='127.0.0.2',
                       network=ipaddress.ip_network('127.0.0.0/30'))]), \
                 patch('radio_search.discover', new=AsyncMock(return_value=[])), \
                 patch('radio_search.asyncio.open_connection', side_effect=connect):
                rows = await search(on_found=found.append)
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(found), 1)
            self.assertEqual(sessions, ['protocol'])
        finally:
            server.close()
            await server.wait_closed()

    async def test_name_is_bound_to_the_device_myinfo_identity(self):
        """An unrelated cached node name must not replace the connected radio's own name."""
        requests = []

        async def radio(reader, writer):
            """Serve an unrelated node first, then the actual radio's MyInfo and own node."""
            try:
                self.assertEqual(await reader.readexactly(32), b'\xc3' * 32)
                header = await reader.readexactly(4)
                request = mesh_pb2.ToRadio()
                request.ParseFromString(await reader.readexactly(int.from_bytes(header[2:4], 'big')))
                requests.append(request.want_config_id)
                unrelated = mesh_pb2.FromRadio()
                unrelated.node_info.num = 5
                unrelated.node_info.user.long_name = 'Another mesh participant'
                info = mesh_pb2.FromRadio()
                info.my_info.my_node_num = 0x1234b2c3
                own = mesh_pb2.FromRadio()
                own.node_info.num = 0x1234b2c3
                own.node_info.user.long_name = 'Fixture Radio'
                writer.write(frame(unrelated) + frame(info) + frame(own))
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(radio, '127.0.0.1', 0)
        try:
            result = await probe_endpoint('127.0.0.1', server.sockets[0].getsockname()[1])
            self.assertEqual(result['name'], 'Fixture Radio')
            self.assertEqual(result['radio_id'], 0x1234b2c3)
            self.assertEqual(result['label'], f'Fixture Radio — 127.0.0.1:{result["port"]} (Wi-Fi)')
            self.assertEqual(requests, [NODELESS_CONFIG])
        finally:
            server.close()
            await server.wait_closed()

    async def test_an_open_non_meshtastic_service_is_not_a_radio(self):
        """A generic port-accepting router/service must never become a selectable candidate."""
        async def service(reader, writer):
            """Return a non-PhoneAPI response on the expected TCP port."""
            writer.write(b'HTTP/1.1 200 OK\r\n\r\nnot a radio')
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(service, '127.0.0.1', 0)
        try:
            self.assertIsNone(await probe_endpoint('127.0.0.1', server.sockets[0].getsockname()[1]))
        finally:
            server.close()
            await server.wait_closed()


if __name__ == '__main__':
    unittest.main()
