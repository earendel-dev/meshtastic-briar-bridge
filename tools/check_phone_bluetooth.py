"""Keep an explicitly supplied owner test profile online for bidirectional Bluetooth acceptance."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app_profile import AppProfile
from briar_backend import BriarBackend


async def run(directory):
    """Use only authenticated saved contacts; disable LAN and Tor for the entire acceptance run."""
    profile = AppProfile(directory)
    profile.load()
    backend = BriarBackend(ROOT, profile.account)
    stop = profile.directory / '.stop-bluetooth-check'
    if stop.exists():
        stop.unlink()
    try:
        status = await backend.start(profile.values['nickname'], profile.values['account_password'],
                                     lan=False, bluetooth=True, internet=False)
        if status['authorId'] != profile.values.get('author_id'):
            raise ValueError('Account identity changed')
        contacts = await backend.request('GET', 'contacts')
        if len(contacts) != 1 or not contacts[0]['verified']:
            raise ValueError('Acceptance requires exactly one verified owner contact')
        contact = contacts[0]
        baseline = {row['id'] for row in await backend.read_private(contact)}
        print(json.dumps(dict(ready=True, lan=False, internet=False, duration_seconds=900)), flush=True)
        deadline = time.monotonic() + 900
        previous = None
        incoming = set()
        while time.monotonic() < deadline and not stop.exists():
            status = await backend.request('GET', 'bridge/status')
            channel = status['channels']['bluetooth']
            state = dict(bluetooth=channel['state'], connected_contacts=channel['connectedContacts'],
                         last_failure=channel['lastFailure'])
            if state != previous:
                print(json.dumps(state), flush=True)
                previous = state
            for row in await backend.read_private(contact):
                if not row.get('local', True) and row['id'] not in baseline | incoming:
                    incoming.add(row['id'])
                    if channel['connectedContacts'] > 0:
                        print(json.dumps(dict(private_bluetooth_received=True,
                                              received_messages=len(incoming))), flush=True)
                        await backend.send_private(contact, 'Received by MeshBridge over Bluetooth.')
            await asyncio.sleep(1)
    finally:
        await backend.stop()
        profile.close()


def main():
    """Require a deliberate private profile path rather than probing a user's normal account."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path, required=True)
    options = parser.parse_args()
    asyncio.run(run(options.profile))


if __name__ == '__main__':
    main()
