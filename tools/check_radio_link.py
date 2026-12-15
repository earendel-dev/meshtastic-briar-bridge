"""Check private PKI traffic between two explicitly supplied owner-controlled radios."""
import argparse
import asyncio
import json
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from radio_client import RadioClient, owned_call


async def check(first_host, second_host):
    """Send only one private test packet per direction; never broadcast public traffic."""
    received = [[], []]
    clients = [RadioClient(lambda packet: received[0].append(packet)),
               RadioClient(lambda packet: received[1].append(packet))]
    try:
        states = []
        for client, host in zip(clients, (first_host, second_host)):
            states.append(await owned_call(client.connect, dict(kind='wifi', address=host, port=4403)))
        peers = [next((n for n in state['nodes'] if n['id'] == states[1 - index]['radio_id']), None)
                 for index, state in enumerate(states)]
        assert all(peer and peer['key'] for peer in peers), 'A peer PKI key is not available in the native node cache'
        for index in range(2):
            text = 'MeshBriar private link check ' + secrets.token_hex(5)
            await owned_call(clients[index].send_private, states[index]['radio_id'], peers[index]['id'], peers[index]['key'], text)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                packets = [p for p in received[1 - index] if p.get('decoded', {}).get('text') == text]
                if packets:
                    assert packets[0].get('pkiEncrypted') is True
                    assert packets[0].get('to') == states[1 - index]['radio_id']
                    break
                await asyncio.sleep(1)
            else:
                raise AssertionError('Private radio packet was not observed at its selected recipient')
        print(json.dumps(dict(private_radio_both_directions=True, pki=True, public_broadcasts=False)))
    finally:
        for client in clients:
            await owned_call(client.close)


def main():
    """Require explicit device addresses rather than embedding operational endpoint details."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first')
    parser.add_argument('second')
    args = parser.parse_args()
    asyncio.run(check(args.first, args.second))


if __name__ == '__main__':
    main()
