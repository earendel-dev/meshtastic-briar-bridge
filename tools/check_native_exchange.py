"""Verify real Briar contact establishment and messaging between owned test accounts."""
import asyncio
import json
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from briar_backend import BriarBackend
from briar_tor import BriarTor


async def main():
    """Exchange mutual links, await authenticated connection, and prove idempotent send."""
    scope = ROOT / 'work' / ('exchange ' + secrets.token_hex(5))
    first = BriarBackend(ROOT, scope / 'first')
    second = BriarBackend(ROOT, scope / 'second')
    first_tor, second_tor = BriarTor(first), BriarTor(second)
    event_task = None
    try:
        await asyncio.gather(first.start('MeshBriarTestA', secrets.token_urlsafe(40), lan=False),
                             second.start('MeshBriarTestB', secrets.token_urlsafe(40), lan=False))
        links = await asyncio.gather(first.request('GET', 'contacts/add/link'),
                                     second.request('GET', 'contacts/add/link'))
        await asyncio.gather(first_tor.connect('snowflake'), second_tor.connect('snowflake'))
        await asyncio.gather(
            first.request('POST', 'contacts/add/pending', dict(link=links[1]['link'], alias='Test B')),
            second.request('POST', 'contacts/add/pending', dict(link=links[0]['link'], alias='Test A')))
        deadline = time.monotonic() + 600
        last = None
        while time.monotonic() < deadline:
            contacts = await asyncio.gather(first.request('GET', 'contacts'), second.request('GET', 'contacts'))
            status = await asyncio.gather(first.request('GET', 'bridge/status'), second.request('GET', 'bridge/status'))
            state = [(len(rows), item['tor']) for rows, item in zip(contacts, status)]
            if state != last:
                print(json.dumps(dict(phase='connecting', states=state)), flush=True)
                last = state
            if all(rows and rows[0]['connected'] for rows in contacts):
                break
            await asyncio.sleep(5)
        else:
            raise AssertionError('Native mutual contacts did not connect within ten minutes')
        operation = secrets.token_hex(24)
        text = 'MeshBriar native integration check ' + secrets.token_hex(8)

        async def incoming_event():
            """Observe a real authenticated private-message event from the receiving core."""
            stream = second.events()
            try:
                async for event in stream:
                    if event['name'] == 'ConversationMessageReceivedEvent' and event['data'].get('text') == text:
                        return event['data']
            finally:
                await stream.aclose()

        event_task = asyncio.create_task(incoming_event())
        await asyncio.sleep(.5)
        receipt = await first.send_private(contacts[0][0], text, operation)
        duplicate = await first.send_private(contacts[0][0], text, operation)
        assert receipt['id'] == duplicate['id'] and duplicate['duplicate']
        try:
            await first.send_private(contacts[0][0], text + ' changed', operation)
        except Exception as error:
            assert '409' in str(error)
        else:
            raise AssertionError('A reused operation ID accepted different content')
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            rows = await second.read_private(contacts[1][0])
            matching = [r for r in rows if r.get('text') == text and r.get('local') is False]
            if matching:
                assert len(matching) == 1
                break
            await asyncio.sleep(2)
        else:
            raise AssertionError('Native private message was not delivered')
        observed = await asyncio.wait_for(event_task, 30)
        specific = await second.read_private(contacts[1][0], observed['id'])
        assert len(specific) == 1 and specific[0]['text'] == text
        wrong = dict(contacts[1][0], author=dict(id='unrelated-author'))
        try:
            await second.read_private(wrong)
        except Exception as error:
            assert '404' in str(error)
        else:
            raise AssertionError('History read ignored the expected author')
        forum = await first.request('POST', 'forums', dict(name='Native test forum'))
        await first.request('POST', 'bridge/forum/invite', dict(groupId=forum['id'], contactId=contacts[0][0]['contactId']))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            invitations = await second.request('GET', 'bridge/forum/invitations')
            if invitations:
                invitation = invitations[0]
                await second.request('POST', 'bridge/forum/respond', dict(groupId=invitation['id'],
                    contactId=contacts[1][0]['contactId'], accept=True))
                break
            await asyncio.sleep(2)
        else:
            raise AssertionError('Native forum invitation did not arrive')
        await first.request('POST', 'bridge/forum/posts', dict(groupId=forum['id'], text='Native forum post'))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            rows = await second.request('GET', 'bridge/forum/posts', params={'group': forum['id']})
            if any(row.get('text') == 'Native forum post' for row in rows):
                break
            await asyncio.sleep(2)
        else:
            raise AssertionError('Native forum post did not arrive')
        assert first_tor.state['progress'] == second_tor.state['progress'] == 100
        await first_tor.new_circuit()
        await asyncio.gather(first_tor.disconnect(), second_tor.disconnect())
        print(json.dumps(dict(native_exchange=True, mutual_contacts=True,
                              encrypted_private=True, idempotent_retry=True,
                              native_forums=True, tor_only=True, control_progress=True)), flush=True)
    finally:
        if event_task and not event_task.done():
            event_task.cancel()
            await asyncio.gather(event_task, return_exceptions=True)
        await asyncio.gather(first_tor.disconnect(), second_tor.disconnect(), return_exceptions=True)
        await asyncio.gather(first.stop(), second.stop())


if __name__ == '__main__':
    asyncio.run(main())
