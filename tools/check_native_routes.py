"""Verify private Briar routing and independent forum/blog synchronization without RF."""
import asyncio
import argparse
import json
import hashlib
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app_profile import AppProfile
from briar_backend import BackendError, BriarBackend
from bridge_engine import BridgeEngine
from check_native_nearby import until
from public_bridge import MARKER, radio_text


class RadioSink:
    """Capture PKI handoffs without making any physical radio connection or sending RF packets."""

    def __init__(self):
        """Keep a single deliberately selected peer and its immutable test key."""
        self.sent = []
        self.public_sent = []

    def snapshot(self):
        """Return the same cryptographic endpoint for each route identity check."""
        return dict(connected=True, radio_id=10, nodes=[dict(id=20, key='fixture-key', name='Mesh peer')],
            channels=[dict(index=1, name='MeshChat', fingerprint=hashlib.sha256(b'isolated-channel-key').hexdigest())])

    def send_public(self, scope, text, guard):
        """Capture channel broadcasts independently of the private recipient sink."""
        assert guard() and scope[1:3] == (10, 1)
        self.public_sent.append(text)

    def send_private(self, radio, peer, key, text, on_result=None):
        """Record a native-engine handoff while deliberately providing no physical delivery claim."""
        self.sent.append((radio, peer, key, text))
        return len(self.sent)

    def close_transport(self):
        """Expose the normal cleanup boundary without touching a system transport."""

    def close(self):
        """Release the inert radio owner through the same boundary as RadioClient."""


async def pair(first, second):
    """Establish verified contacts using native BQP over LAN, with Bluetooth and Tor disabled."""
    left, right = await asyncio.gather(first.request('POST', 'bridge/nearby/start', {}),
                                     second.request('POST', 'bridge/nearby/start', {}))
    await asyncio.gather(first.request('POST', 'bridge/nearby/scan', dict(session=left['session'], payload=right['payload'])),
                         second.request('POST', 'bridge/nearby/scan', dict(session=right['session'], payload=left['payload'])))
    await asyncio.gather(until(lambda: first.request('GET', 'bridge/nearby'), lambda r: r['state'] == 'connected'),
                         until(lambda: second.request('GET', 'bridge/nearby'), lambda r: r['state'] == 'connected'))
    await asyncio.gather(first.request('POST', 'bridge/nearby/stop', dict(session=left['session'])),
                         second.request('POST', 'bridge/nearby/stop', dict(session=right['session'])))


async def main(assets=ROOT):
    """Check actual native synchronization, idempotent forum sends and isolated engine queues."""
    scope = ROOT / 'work' / ('route-acceptance-' + secrets.token_hex(5))
    profile = AppProfile(scope / 'profile')
    profile.load()
    first, second = BriarBackend(assets, scope / 'a'), BriarBackend(assets, scope / 'b')
    engine = None
    try:
        a, b = await asyncio.gather(first.start('RouteA', secrets.token_urlsafe(40), lan=True, bluetooth=False, internet=False),
                                   second.start('RouteB', secrets.token_urlsafe(40), lan=True, bluetooth=False, internet=False))
        await asyncio.gather(until(lambda: first.request('GET', 'bridge/status'), lambda r: r['lan'] == 'ACTIVE'),
                             until(lambda: second.request('GET', 'bridge/status'), lambda r: r['lan'] == 'ACTIVE'))
        await pair(first, second)
        print(json.dumps(dict(phase='native_contacts_paired')), flush=True)
        contacts_a, contacts_b = await asyncio.gather(first.request('GET', 'contacts'), second.request('GET', 'contacts'))
        await first.send_private(contacts_a[0], 'Native route link readiness')
        try:
            await until(lambda: second.read_private(contacts_b[0]),
                        lambda rows: any(row['text'] == 'Native route link readiness' for row in rows), seconds=20)
        except TimeoutError:
            negotiation = await asyncio.gather(first.request('GET', 'bridge/sync/state'), second.request('GET', 'bridge/sync/state'))
            print(json.dumps(dict(local_control_id_collision=bool(set(negotiation[0][0]['localUpdates']) & set(negotiation[1][0]['localUpdates'])),
                visibilities=[row[0]['privateVisibility'] for row in negotiation],
                remote_updates=[len(row[0]['remoteUpdates']) for row in negotiation])), flush=True)
            for backend in (first, second):
                status = await backend.request('GET', 'bridge/status')
                rows = await backend.read_private(contacts_a[0] if backend is first else contacts_b[0])
                headers = [{key: row.get(key) for key in ('local', 'sent', 'seen', 'type')} for row in rows]
                print(json.dumps(dict(channels=status['channels'], private_headers=headers,
                    diagnostics=await backend.request('GET', 'bridge/diagnostics'))), flush=True)
            raise
        print(json.dumps(dict(phase='private_lan_delivery_confirmed')), flush=True)
        forum = await first.request('POST', 'forums', dict(name='Isolated routing forum'))
        await first.request('POST', 'bridge/forum/invite', dict(groupId=forum['id'], contactId=contacts_a[0]['contactId']))
        print(json.dumps(dict(phase='forum_invitation_sent')), flush=True)
        invitations = await until(lambda: second.request('GET', 'bridge/forum/invitations'), bool)
        await second.request('POST', 'bridge/forum/respond', dict(groupId=invitations[0]['id'],
            contactId=contacts_b[0]['contactId'], accept=True))
        await until(lambda: second.request('GET', 'forums'), lambda rows: any(row['id'] == forum['id'] for row in rows))
        print(json.dumps(dict(phase='forum_joined')), flush=True)
        operation = secrets.token_hex(24)
        sent = await first.send_forum(forum['id'], 'Idempotent forum post', operation)
        duplicate = await first.send_forum(forum['id'], 'Idempotent forum post', operation)
        assert sent['id'] == duplicate['id'] and duplicate['duplicate']
        try:
            await first.send_forum(forum['id'], 'Different content', operation)
        except BackendError as error:
            assert str(error) == 'local_api_http_409'
        else:
            raise AssertionError('Forum receipt allowed content substitution')
        await until(lambda: second.read_channel('forum', forum['id']), lambda rows: any(row['id'] == sent['id'] for row in rows))
        engine = BridgeEngine(assets, profile, lambda event: None, lambda *event: None)
        engine.backend = first
        engine.status = a
        engine.contacts = contacts_a
        engine.radio = RadioSink()
        engine.sources = dict(forum=await first.request('GET', 'forums'), blog=await first.request('GET', 'bridge/blogs'))
        await engine.start_bridge(contacts_a[0]['author']['id'], 20, 'both', 'automatic', 60, 'fixture-key')
        await second.send_private(contacts_b[0], 'New private participant message')
        await until(lambda: first.read_private(contacts_a[0]),
                    lambda rows: any(row.get('text') == 'New private participant message' for row in rows))
        await engine._collect()
        await engine._drain()
        assert engine.radio.sent[-1][-1] == 'RouteB: New private participant message'
        engine._radio_packet(dict(id=55, **{'from': 20, 'to': 10}, pkiEncrypted=True,
                                  decoded=dict(portnum='TEXT_MESSAGE_APP', text='PKI radio private reply')))
        await engine._collect()
        await engine._drain()
        await until(lambda: second.read_private(contacts_b[0]),
                    lambda rows: any(row.get('text') == 'Mesh peer: PKI radio private reply' for row in rows))
        await second.request('POST', 'bridge/forum/posts', dict(groupId=forum['id'], text='Administrator forum post'))
        await until(lambda: first.read_channel('forum', forum['id']),
                    lambda rows: any(row['text'] == 'Administrator forum post' for row in rows))
        blogs = await until(lambda: first.request('GET', 'bridge/blogs'),
                            lambda rows: any(row['authorId'] == b['authorId'] for row in rows))
        blog = next(row for row in blogs if row['authorId'] == b['authorId'])
        await second.request('POST', 'blogs/posts', dict(text='Administrator blog publication'))
        await until(lambda: first.read_channel('blog', blog['id'], b['authorId']),
                    lambda rows: any(row['text'] == 'Administrator blog publication' for row in rows))
        await engine._collect()
        assert len(engine.radio.sent) == 1
        assert len(engine.store.routes[engine.route.key]['queue']) == 1
        for kind, identifier in (('forum', forum['id']), ('blog', blog['id'])):
            try:
                await engine.start_bridge(identifier, 20, 'radio', 'automatic', 60, 'fixture-key', kind)
            except ValueError:
                pass
            else:
                raise AssertionError('Retired group route was accepted')
        settings = dict(enabled=True, source=forum['id'], channel=1, direction='both', mode='automatic', interval=60)
        args = [contacts_a[0]['author']['id'], 20, 'both', 'automatic', 60, 'fixture-key']
        await engine.configure_modes(True, settings, args, True)
        await engine._collect_public()
        await engine.public_bridge.tick()
        assert not engine.radio.public_sent, 'Existing forum history was replayed'
        post = await second.request('POST', 'bridge/forum/posts', dict(groupId=forum['id'], text='New public native participant text'))
        await until(lambda: first.read_channel('forum', forum['id']), lambda rows: any(row['id'] == post['id'] for row in rows))
        await engine._collect_public()
        await engine.public_bridge.tick()
        assert len(engine.radio.public_sent) == 1
        frame = engine.radio.public_sent[0]
        assert MARKER.match(frame) and radio_text(frame) == 'RouteB: New public native participant text'
        await engine._collect_public()
        assert not engine.public_bridge.queues[engine.public_bridge.scope], 'Native post was queued twice'
        engine._radio_packet(dict(id=56, **{'from': 20, 'to': 0xffffffff}, channel=1,
            decoded=dict(portnum=1, text='Channel radio public reply')))
        await engine.public_bridge.tick()
        await until(lambda: second.read_channel('forum', forum['id']),
            lambda rows: any(row['text'] == '20: Channel radio public reply' for row in rows))
        # Retrying prior to a lost response must not create a second post after the upgrade.
        legacy = '[MB1:' + 'c' * 24 + ':1/1] [Mesh] Legacy radio post'
        legacy_operation = secrets.token_hex(24)
        await first.send_forum(forum['id'], legacy, legacy_operation)
        await engine._public_send_chat(forum['id'], legacy, legacy_operation)
        rows = await first.read_channel('forum', forum['id'])
        assert [row['text'] for row in rows if 'Legacy radio post' in row['text']] == [legacy]
        assert engine.active, 'Public bridge displaced private route'
        await engine.configure_modes(False, settings, None)
        assert not engine.active and engine.public_bridge.active
        await engine.configure_modes(True, dict(settings, enabled=False), args)
        assert engine.active and not engine.public_bridge.active
        print(json.dumps(dict(native_private_to_radio=True, radio_to_native_private=True,
            administrator_forum_sync=True, forum_idempotency=True, administrator_blog_sync=True,
            public_forum_to_channel=True, channel_to_native_forum=True, no_history_replay=True,
            independent_private_public_switches=True, physical_radio_transmission=False)))
    finally:
        if engine:
            await engine.close()
        await asyncio.gather(first.stop(), second.stop())
        profile.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-root', type=Path, default=ROOT)
    asyncio.run(main(parser.parse_args().assets_root))
