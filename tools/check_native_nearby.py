"""Exercise real native BQP QR exchange and private messaging without Tor or phone pairing."""
import asyncio
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication
from briar_backend import BackendError, BriarBackend
from gui.nearby import decode_qr
from gui.qr import payload_qr


async def until(operation, predicate, seconds=90):
    """Wait for an actual native condition within a finite acceptance budget."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = await operation()
        if predicate(value):
            return value
        await asyncio.sleep(.25)
    raise TimeoutError('Native nearby acceptance condition timed out')


async def main(assets=ROOT):
    """Verify QR byte compatibility, stale-session rejection, BQP contact auth and LAN delivery."""
    app = QApplication.instance() or QApplication([])
    scratch = tempfile.TemporaryDirectory(prefix='nearby-check-', dir=ROOT / 'work')
    scope = Path(scratch.name)
    first = BriarBackend(assets, scope / 'a')
    second = BriarBackend(assets, scope / 'b')
    arrival = None
    try:
        password_a = secrets.token_urlsafe(40)
        await asyncio.gather(first.start('NearbyA', password_a,
            lan=True, bluetooth=False, internet=False),
            second.start('NearbyB', secrets.token_urlsafe(40), lan=True, bluetooth=False, internet=False))
        await until(lambda: first.request('GET', 'bridge/status'), lambda r: r['lan'] == 'ACTIVE')
        await until(lambda: second.request('GET', 'bridge/status'), lambda r: r['lan'] == 'ACTIVE')
        started = await asyncio.gather(*(first.request('POST', 'bridge/nearby/start', {}) for _ in range(2)))
        assert all(result['payload'] for result in started)
        assert len({result['session'] for result in started}) == 2
        left = await first.request('GET', 'bridge/nearby')
        assert left['session'] in {result['session'] for result in started}
        obsolete = next(result for result in started if result['session'] != left['session'])
        try:
            await first.request('POST', 'bridge/nearby/stop', dict(session=obsolete['session']))
        except BackendError as error:
            assert str(error) == 'local_api_http_409'
        else:
            raise AssertionError('Obsolete close was accepted')
        assert (await first.request('GET', 'bridge/nearby'))['session'] == left['session']
        try:
            await first.request('POST', 'bridge/nearby/scan', dict(session=left['session'],
                payload=base64.b64encode(b'briar://not-a-nearby-payload').decode()))
        except BackendError as error:
            assert str(error) == 'local_api_http_400'
        else:
            raise AssertionError('Remote link accepted as nearby payload')
        right = await second.request('POST', 'bridge/nearby/start', {})
        assert left['payload'] and right['payload']
        for value in (left, right):
            encoded = decode_qr(payload_qr(base64.b64decode(value['payload'])).toImage())
            assert encoded == value['payload']
        await asyncio.gather(
            first.request('POST', 'bridge/nearby/scan', dict(session=left['session'], payload=right['payload'])),
            second.request('POST', 'bridge/nearby/scan', dict(session=right['session'], payload=left['payload'])))
        await asyncio.gather(
            until(lambda: first.request('GET', 'bridge/nearby'), lambda r: r['state'] == 'connected'),
            until(lambda: second.request('GET', 'bridge/nearby'), lambda r: r['state'] == 'connected'))
        contacts_a = await first.request('GET', 'contacts')
        contacts_b = await second.request('GET', 'contacts')
        assert len(contacts_a) == len(contacts_b) == 1
        assert contacts_a[0]['verified'] and contacts_b[0]['verified']
        await first.request('POST', 'bridge/nearby/stop', dict(session=left['session']))
        await second.request('POST', 'bridge/nearby/stop', dict(session=right['session']))
        text = 'Native nearby QR exchange check. ' * 25

        async def read_arrival():
            """Observe a normal event larger than the server's incoming auth message cap."""
            stream = second.events()
            try:
                async for event in stream:
                    if event['name'] == 'ConversationMessageReceivedEvent' and event['data'].get('text') == text:
                        return True
            finally:
                await stream.aclose()

        arrival = asyncio.create_task(read_arrival())
        await asyncio.sleep(.5)
        await first.send_private(contacts_a[0], text)
        await until(lambda: second.read_private(contacts_b[0]),
                    lambda rows: any(row['text'] == text and not row['local'] for row in rows))
        assert await asyncio.wait_for(arrival, 20)
        book = await first.request('GET', 'bridge/contacts')
        assert len(book) == 1 and book[0]['verified']
        assert abs(time.time() - book[0]['added_at']) < 120
        contact = dict(book[0])
        note = 'Private local note: <b>literal</b> \u042f'
        await first.request('POST', 'bridge/contacts/note', dict(contactId=contact['contactId'], key=contact['key'], note=note))
        assert (await first.request('GET', 'bridge/contacts'))[0]['note'] == note
        assert (await second.request('GET', 'bridge/contacts'))[0]['note'] == ''
        try:
            await first.request('POST', 'bridge/contacts/delete', dict(contactId=contact['contactId'], key='wrong-author'))
        except BackendError as error:
            assert str(error) == 'local_api_http_409'
        else:
            raise AssertionError('Stale author was allowed to delete a contact')
        assert len(await first.request('GET', 'contacts')) == 1
        await first.stop()
        await second.stop()
        await first.start('NearbyA', password_a, lan=False, bluetooth=False, internet=False)
        restored = await first.request('GET', 'bridge/contacts')
        assert restored[0]['key'] == contact['key'] and restored[0]['added_at'] == contact['added_at']
        assert restored[0]['note'] == note
        assert not restored[0]['connected']
        await first.request('POST', 'bridge/contacts/delete', dict(contactId=contact['contactId'], key=contact['key']))
        assert await first.request('GET', 'contacts') == []
        assert await first.request('GET', 'bridge/contacts') == []
        print(json.dumps(dict(binary_qr_roundtrip=True, concurrent_nearby_starts=True, stale_session_rejected=True,
            remote_qr_rejected=True, native_bqp=True, verified_contacts=True, contact_dates_persisted=True,
            identity_checked_deletion=True, native_contact_removed=True, local_notes_persisted=True,
            private_lan_delivery=True, native_websocket_delivery=True, tor_required=False)))
    finally:
        if arrival and not arrival.done():
            arrival.cancel()
            await asyncio.gather(arrival, return_exceptions=True)
        await asyncio.gather(first.stop(), second.stop())
        scratch.cleanup()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, default=ROOT)
    asyncio.run(main(parser.parse_args().assets))
