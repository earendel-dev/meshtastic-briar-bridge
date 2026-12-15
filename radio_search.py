"""Verify real Meshtastic PhoneAPI identities before listing Wi-Fi radio candidates."""
import asyncio
import contextlib

from meshtastic.protobuf import mesh_pb2
from radio_discovery import discover
from radio_networks import connected_networks
from radio_ownership import named_selection

START = b'\x94\xc3'
NODELESS_CONFIG = 69420


def display_name(value):
    """Keep one bounded plain-text name without control or directional-format characters."""
    value = ''.join(character for character in str(value or '') if ord(character) >= 32
                    and ord(character) != 127 and not '\u202a' <= character <= '\u202e'
                    and not '\u2066' <= character <= '\u2069')
    return ' '.join(value.split())[:40]


async def probe_endpoint(host, port=4403, timeout=1.5, on_connected=None):
    """Read a bounded nodeless configuration and bind the displayed name to actual MyInfo."""
    writer = None
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), min(.8, timeout))
            if on_connected:
                on_connected((host, port))
            request = mesh_pb2.ToRadio()
            request.want_config_id = NODELESS_CONFIG
            body = request.SerializeToString()
            writer.write(b'\xc3' * 32 + START + len(body).to_bytes(2, 'big') + body)
            await writer.drain()
            buffer = bytearray()
            own_id, names = None, {}
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    return None
                buffer.extend(chunk)
                if len(buffer) > 65536:
                    return None
                while len(buffer) >= 4:
                    if buffer[:2] != START:
                        del buffer[0]
                        continue
                    length = int.from_bytes(buffer[2:4], 'big')
                    if length > 512:
                        return None
                    if len(buffer) < length + 4:
                        break
                    frame = bytes(buffer[4:length + 4])
                    del buffer[:length + 4]
                    message = mesh_pb2.FromRadio()
                    try:
                        message.ParseFromString(frame)
                    except Exception:
                        continue
                    kind = message.WhichOneof('payload_variant')
                    if kind == 'my_info':
                        own_id = message.my_info.my_node_num
                    elif kind == 'node_info' and len(names) < 256:
                        user = message.node_info.user
                        names[message.node_info.num] = display_name(user.long_name or user.short_name)
                    if own_id is not None and own_id in names and own_id not in (0, 0xffffffff):
                        short = f'{own_id & 0xffff:04x}'
                        name = names[own_id] or short
                        selection = named_selection(dict(kind='wifi', address=host, port=port), name, own_id)
                        return dict(selection, discovery='verified')
    except (OSError, TimeoutError, ValueError):
        return None
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), .5)


async def search(excluded=(), on_found=None):
    """Collect every verified local radio, retaining two-pass discovery and explicit identity labels."""
    local = await asyncio.to_thread(connected_networks)
    if not local:
        return []
    own = {row['ip'] for row in local} | set(excluded)
    advertised = set(await discover(local, excluded, seconds=1.5))
    candidates = {str(ip) for row in local for ip in row['network'].hosts() if str(ip) not in own}
    gate = asyncio.Semaphore(64)
    opened, verified, by_identity = set(), set(), {}

    async def identify(endpoint, budget):
        """Perform verification on the original connection rather than occupying a radio twice."""
        async with gate:
            result = await probe_endpoint(*endpoint, timeout=budget, on_connected=opened.add)
            if result:
                verified.add(endpoint)
                if result['radio_id'] not in by_identity:
                    by_identity[result['radio_id']] = result
                    if on_found:
                        on_found(dict(result))

    await asyncio.gather(*(identify(endpoint, 1.5) for endpoint in sorted(advertised)[:64]))
    endpoints = {(host, 4403) for host in candidates} | advertised
    await asyncio.gather(*(identify(endpoint, 1.5) for endpoint in sorted(endpoints - verified)))
    await asyncio.gather(*(identify(endpoint, 3 if endpoint in opened else .5)
                          for endpoint in sorted(endpoints - verified)))
    return sorted(by_identity.values(), key=lambda row: (row['name'].casefold(), row['address']))
