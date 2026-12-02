"""Verify forwarding boundaries using actual queue encryption and deterministic native adapters."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app_profile import AppProfile
from bridge_engine import BridgeEngine
from route_store import Route
from briar_backend import BackendError
import secure_config


class BackendFixture:
    """Return selected native-message fixtures and record author-bound outgoing calls."""

    def __init__(self):
        """Initialize unrelated, local and incoming conversation entries."""
        self.rows = []
        self.sent = []
        self.channel_rows = {}
        self.forum_sent = []

    async def request(self, *args):
        """Return an isolated message snapshot for a conversation-history request."""
        return list(self.rows)

    async def read_private(self, *args):
        """Return a fixture snapshot for the author-bound reader."""
        return list(self.rows)

    async def send_private(self, contact, text, operation):
        """Record the immutable cryptographic recipient used for a forwarding attempt."""
        self.sent.append((contact['author']['id'], text, operation))

    async def read_channel(self, kind, group, author=None, message_id=None):
        """Keep channel fixture rows scoped by protocol type and cryptographic group identifier."""
        rows = self.channel_rows.get((kind, group), [])
        return [row for row in rows if message_id is None or row['id'] == message_id]

    async def send_forum(self, group, text, operation):
        """Record source-bound forum publications without sending real messages."""
        self.forum_sent.append((group, text, operation))


class RadioFixture:
    """Expose a PKI-capable radio and record actual packet handoff attempts."""

    def __init__(self):
        """Create one expected peer and a separate unrelated node."""
        self.key = 'key-A'
        self.connected = True
        self.sent = []

    def snapshot(self):
        """Report a mutable peer key to exercise identity changes during a live session."""
        return dict(connected=self.connected, radio_id=10, nodes=[dict(id=20, key=self.key)])

    def send_private(self, radio, peer, key, text, on_result=None):
        """Record a PKI send without transmitting any real LoRa traffic."""
        self.sent.append((radio, peer, key, text))
        if on_result:
            on_result(dict(decoded=dict(routing={})))
        return 1


class BridgeEngineTests(unittest.IsolatedAsyncioTestCase):
    """Prove that administrator, public, unrelated and stale-key packets cannot cross routes."""

    async def asyncSetUp(self):
        """Create a real encrypted store with protocol adapters that never touch hardware."""
        self.temp = tempfile.TemporaryDirectory()
        self.profile = AppProfile(Path(self.temp.name) / 'profile')
        self.profile.load()
        self.events = []
        self.engine = BridgeEngine(Path(__file__).resolve().parents[1], self.profile, lambda event: None,
                                   lambda *event: self.events.append(event))
        self.engine.backend = BackendFixture()
        self.engine.radio = RadioFixture()
        self.engine.contacts = [dict(contactId=1, author=dict(id='author-A', name='Duplicate name'))]
        self.engine.route = Route('author-A', 10, 20, 'key-A')
        self.engine.active = True

    async def asyncTearDown(self):
        """Close component resources and release the protected fixture profile."""
        await self.engine.updater.stop()
        secure_config.forget(self.profile.path)
        self.temp.cleanup()

    async def test_admin_messages_never_forward(self):
        """Only incoming private messages from the selected conversation enter the radio queue."""
        self.engine.backend.rows = [dict(id='admin', local=True, type='PrivateMessage', text='administrator'),
            dict(id='invite', local=False, type='ForumInvitationRequest', text='invitation'),
            dict(id='private', local=False, type='PrivateMessage', text='incoming')]
        await self.engine._collect()
        await self.engine._collect()
        rows = self.engine.store.pending(self.engine.route, 'radio')
        self.assertEqual([r['text'] for r in rows], ['Duplicate name: incoming'])
        await self.engine._drain()
        self.assertEqual(self.engine.radio.sent, [(10, 20, 'key-A', 'Duplicate name: incoming')])

    async def test_retired_forum_and_blog_routes_cannot_start_or_drain_legacy_queues(self):
        """Obsolete group settings cannot publish retained work or open a radio route."""
        for kind in ('forum', 'blog'):
            with self.subTest(source=kind):
                with patch.object(self.engine.radio, 'snapshot', side_effect=AssertionError('Unexpected SDK access')):
                    with self.assertRaises(ValueError):
                        await self.engine.start_bridge('group-A', 20, 'radio', 'automatic', 60, 'key-A', kind)
                route = Route('author-A', 10, 20, 'key-A', kind, 'group-A')
                self.engine.route = route
                self.engine.store.enqueue(route, 'radio', 'native', 'legacy group payload')
                self.engine.store.enqueue(route, 'briar', 'radio', 'legacy group reply')
                self.engine.active = True
                await self.engine._drain()
                self.assertFalse(self.engine.active)
                self.assertEqual(len(self.engine.store.pending(route, 'radio')), 1)
                self.assertEqual(len(self.engine.store.pending(route, 'briar')), 1)
        self.assertEqual(self.engine.radio.sent, [])
        self.assertEqual(self.engine.backend.sent + self.engine.backend.forum_sent, [])

    async def test_search_stops_route_and_releases_selected_radio_before_enumeration(self):
        """A new transport search cannot keep the previous bridge radio or forwarding permission."""
        self.engine._selection = dict(kind='wifi', address='fixture')
        with patch.object(self.engine.radio, 'close_transport', create=True) as close, \
                patch('bridge_engine.search_serial', return_value=[dict(kind='serial', address='COM9')]):
            rows = await self.engine.search('serial')
        close.assert_called_once()
        self.assertFalse(self.engine.active)
        self.assertIsNone(self.engine._selection)
        self.assertIsNone(self.profile.values['radio'])
        self.assertEqual(rows, [dict(kind='serial', address='COM9')])

    async def test_permission_change_during_final_snapshot_prevents_radio_handoff(self):
        """Stop and author blocking revoke pending sends across an awaited SDK snapshot."""
        original = self.engine.radio.snapshot
        for action in ('stop', 'block'):
            with self.subTest(action=action):
                self.engine.active = True
                self.engine._last_radio_send = 0
                self.engine.radio.sent.clear()
                self.profile.values['blocked'] = []
                self.engine.store.routes.clear()
                self.engine.store.enqueue(self.engine.route, 'radio', action, 'still pending')
                entered, release = asyncio.Event(), asyncio.Event()
                count = 0

                async def snapshot(function, *args):
                    """Suspend the final device check while a permission command arrives."""
                    nonlocal count
                    if function == original:
                        count += 1
                        if count == 2:
                            entered.set()
                            await release.wait()
                    return function(*args)

                with patch('bridge_engine.owned_call', side_effect=snapshot):
                    draining = asyncio.create_task(self.engine._drain())
                    await asyncio.wait_for(entered.wait(), 2)
                    if action == 'stop':
                        await self.engine.stop_bridge()
                    else:
                        self.profile.values['blocked'] = ['author-A']
                    release.set()
                    await asyncio.wait_for(draining, 2)
                self.assertEqual(self.engine.radio.sent, [])
                self.assertEqual(len(self.engine.store.pending(self.engine.route, 'radio')), 1)

    async def test_stop_during_native_arrival_read_prevents_private_retention(self):
        """Revocation while Core is returning a private message must keep it out of the bridge queue."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def events():
            """Send one selected arrival and keep the event stream open."""
            yield dict(name='ConversationMessageReceivedEvent',
                       data=dict(id='late', contactId=1, type='PrivateMessage', local=False))
            await asyncio.Future()

        async def read(*args):
            """Return private text only after the explicit Stop has reached the worker."""
            entered.set()
            await release.wait()
            return [dict(id='late', type='PrivateMessage', local=False, text='native private fixture')]

        old_route = self.engine.route
        with patch.object(self.engine.backend, 'events', side_effect=events, create=True), \
                patch.object(self.engine.backend, 'read_private', side_effect=read):
            consumer = asyncio.create_task(self.engine._events())
            stopper = None
            try:
                await asyncio.wait_for(entered.wait(), 2)
                stopper = asyncio.create_task(self.engine.stop_bridge())
                await asyncio.sleep(0)
                self.assertFalse(self.engine.active)
                release.set()
                await asyncio.wait_for(stopper, 2)
                self.assertFalse(self.engine.store.pending(old_route, 'radio'))
                self.assertNotIn('late', self.engine._baseline)
            finally:
                release.set()
                consumer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await consumer
                if stopper is not None:
                    await stopper

    async def test_clear_radio_during_start_cannot_leave_bridge_active(self):
        """A queued deselection wins over an in-flight history baseline operation."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def read(*args):
            """Hold the start lock until the explicit radio deselection is waiting."""
            entered.set()
            await release.wait()
            return []

        def close():
            """Close the inert transport without touching the host device."""
            self.engine.radio.connected = False

        with patch.object(self.engine.backend, 'read_private', side_effect=read), \
                patch.object(self.engine.radio, 'close_transport', side_effect=close, create=True):
            starting = asyncio.create_task(self.engine.start_bridge('author-A', 20, 'both', 'automatic', 60, 'key-A'))
            await asyncio.wait_for(entered.wait(), 2)
            clearing = asyncio.create_task(self.engine.clear_radio())
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(starting, clearing), 2)
        self.assertFalse(self.engine.active)
        self.assertIsNone(self.engine._selection)
        self.assertFalse(self.engine.radio.connected)

    async def test_stop_revokes_private_activation_while_history_is_read(self):
        """Stop invalidates unpublished private startup and its saved resume intent."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def read(*args):
            """Hold the private start before it can enable forwarding."""
            entered.set()
            await release.wait()
            return []

        with patch.object(self.engine.backend, 'read_private', side_effect=read):
            starting = asyncio.create_task(self.engine.start_bridge('author-A', 20, 'both', 'automatic', 60, 'key-A'))
            await asyncio.wait_for(entered.wait(), 2)
            stopping = asyncio.create_task(self.engine.stop_bridge())
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(starting, stopping), 2)
        self.assertFalse(self.engine.active)
        self.assertFalse(self.engine._modes_started)
        self.assertFalse(self.profile.values['autonomy']['was_running'])
        self.assertNotIn(('bridge_started',), self.events)

    async def test_resume_snapshot_excludes_public_route_that_is_stopped(self):
        """Saved operational intent preserves only routes actually running at the save boundary."""
        from public_bridge import PublicSettings
        self.engine._selection = dict(kind='serial', address='Fixture')
        self.engine.public_bridge.settings = PublicSettings(enabled=True, source='old-forum', channel=0)
        self.engine.public_bridge.stop()
        await self.engine._persist_resume(True)
        value = self.profile.values['autonomy']
        self.assertTrue(value['was_running'])
        self.assertTrue(value['resume_route']['private'])
        self.assertFalse(value['resume_route']['public']['enabled'])

    async def test_radio_ingress_is_bounded_before_asyncio_dispatch(self):
        """An SDK burst cannot leave unbounded callbacks or overflow notices on the UI path."""
        received = None

        def make_radio(callback):
            """Intercept the same subscriber adapter used by normal engine startup."""
            nonlocal received
            received = callback
            return self.engine.radio

        with patch.object(self.engine, '_open_backend', new_callable=AsyncMock), \
                patch('bridge_engine.RadioClient', side_effect=make_radio):
            await self.engine.start()
        tasks = (self.engine._task, self.engine._events_task, self.engine._public_task,
                 self.engine._monitor_task, self.engine._restore_task)
        for task in tasks:
            task.cancel()
        packet = dict(id=10, to=10, **{'from': 20}, pkiEncrypted=True,
                      decoded=dict(portnum='TEXT_MESSAGE_APP', text='fixture'))
        for _ in range(10_000):
            received(packet)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(self.engine._radio_queue.qsize(), 256)
        self.assertEqual(self.engine._queue_status()['input_dropped'], 9744)
        self.assertEqual(self.events.count(('radio_input_overflow',)), 1)

    async def test_radio_identity_must_be_available_before_briar_handoff(self):
        """Recheck the scoped radio even for buffered traffic heading toward Briar."""
        self.engine.store.enqueue(self.engine.route, 'briar', 'message', 'retained text')
        self.engine.radio.connected = False
        await self.engine._drain()
        self.engine.radio.connected = True
        with patch.object(self.engine.radio, 'snapshot', return_value=dict(connected=True, radio_id=10, nodes=[])):
            await self.engine._drain()
        self.assertEqual(self.engine.backend.sent, [])
        await self.engine._drain()
        self.assertEqual(self.engine.backend.sent[0][:2], ('author-A', 'retained text'))

    async def test_radio_collection_uses_one_snapshot_and_yields_after_burst_slice(self):
        """A burst of valid received text cannot monopolize the route operation lock."""
        for packet_id in range(1, 41):
            self.engine._radio_packet(dict(id=packet_id, to=10, **{'from': 20}, pkiEncrypted=True,
                                           decoded=dict(portnum='TEXT_MESSAGE_APP', text='fixture')))
        with patch.object(self.engine.radio, 'snapshot', wraps=self.engine.radio.snapshot) as snapshot:
            await self.engine._collect()
        self.assertEqual(snapshot.call_count, 1)
        self.assertEqual(len(self.engine.store.pending(self.engine.route, 'briar')), 32)
        self.assertEqual(self.engine._radio_queue.qsize(), 8)

    async def test_limited_shared_capacity_allows_each_leg_to_progress(self):
        """The reverse leg gets the next available slot while unsaved native text stays eligible."""
        route = self.engine.route
        self.engine.backend.rows = [dict(id=f'native-{i}', text=f'post-{i}', local=False,
                                         type='PrivateMessage') for i in range(2)]
        self.engine._radio_packet(dict(id=1, to=10, **{'from': 20}, pkiEncrypted=True,
                                       decoded=dict(portnum=1, text='Radio reply')))
        with patch('route_store.MAX_ITEMS', 1):
            await self.engine._collect()
            first = self.engine.store.pending(route, 'radio')[0]
            self.assertIn('post-0', first['text'])
            self.assertNotIn('native-1', self.engine._baseline)
            self.engine.store.transition(route, first['operation'], 'complete')
            await self.engine._collect()
            reply = self.engine.store.pending(route, 'briar')[0]
            self.assertIn('Radio reply', reply['text'])
            self.engine.store.transition(route, reply['operation'], 'complete')
            await self.engine._collect()
            self.assertIn('post-1', self.engine.store.pending(route, 'radio')[0]['text'])

    async def test_no_source_can_use_a_broadcast_radio_destination(self):
        """Legacy or crafted input cannot turn any Briar source into a public radio route."""
        for source in ('private', 'forum', 'blog'):
            for recipient in (0, 0xffffffff, True, 'all', 10):
                with self.subTest(source=source, recipient=recipient):
                    with self.assertRaises(ValueError):
                        await self.engine.start_bridge('author-A', recipient, 'radio', 'automatic', 60, 'key-A', source)
                    self.assertFalse(self.engine.active)
        self.assertEqual(self.engine.radio.sent, [])

    async def test_direction_and_timing_matrix_with_existing_queues(self):
        """Applied direction gates retained work, including interval and explicit one-shot batches."""
        allowed = {'radio': (0, 1), 'briar': (1, 0), 'both': (1, 1)}
        for direction in allowed:
            for mode in ('automatic', 'interval', 'once'):
                with self.subTest(direction=direction, mode=mode):
                    self.engine.store.routes.clear()
                    self.engine.backend.sent.clear()
                    self.engine.backend.forum_sent.clear()
                    self.engine.radio.sent.clear()
                    self.engine.route = Route('author-A', 10, 20, 'key-A')
                    route = self.engine.route
                    self.engine.active = True
                    self.engine.direction, self.engine.mode = direction, mode
                    self.engine.interval = 60
                    self.engine._last_flush = 1000
                    self.engine._last_radio_send = 0
                    self.engine._batch = None
                    self.engine.store.enqueue(route, 'briar', 'retained-radio', 'to native')
                    self.engine.store.enqueue(route, 'radio', 'retained-native', 'to radio')
                    with patch('bridge_engine.time', SimpleNamespace(monotonic=lambda: 1000)):
                        await self.engine._drain()
                    if mode != 'automatic':
                        self.assertEqual(self.engine.backend.sent + self.engine.backend.forum_sent, [])
                        self.assertEqual(self.engine.radio.sent, [])
                        if mode == 'once':
                            await self.engine.synchronize_once()
                        with patch('bridge_engine.time', SimpleNamespace(monotonic=lambda: 1060)):
                            await self.engine._drain()
                    native, radio = allowed[direction]
                    self.assertEqual(len(self.engine.backend.sent + self.engine.backend.forum_sent), native)
                    self.assertEqual(len(self.engine.radio.sent), radio)
                    self.assertEqual(len(self.engine.store.pending(route, 'briar')), 1 - native)
                    self.assertEqual(len(self.engine.store.pending(route, 'radio')), 1 - radio)
                    if self.engine.backend.sent:
                        self.assertEqual(self.engine.backend.sent[0][:2], ('author-A', 'to native'))
                    if self.engine.radio.sent:
                        self.assertEqual(self.engine.radio.sent[0], (10, 20, 'key-A', 'to radio'))
                    if mode != 'automatic':
                        self.assertIsNone(self.engine._batch, 'Forbidden directions must not hold a batch open')

    async def test_interval_recovers_after_armed_item_is_discarded(self):
        """Discarding the last armed item must not strand all future interval messages."""
        self.engine.mode = 'interval'
        route = self.engine.route
        self.engine.store.enqueue(route, 'briar', 'first', 'discard me')
        await self.engine.synchronize_once()
        operation = self.engine.store.pending(route, 'briar')[0]['operation']
        await self.engine.queue_action(operation, 'discard')
        with patch('bridge_engine.time', SimpleNamespace(monotonic=lambda: 1000)):
            await self.engine._drain()
        self.engine.store.enqueue(route, 'briar', 'second', 'next interval')
        with patch('bridge_engine.time', SimpleNamespace(monotonic=lambda: 1060)):
            await self.engine._drain()
        self.assertEqual([row[1] for row in self.engine.backend.sent], ['next interval'])


    async def test_changed_radio_key_freezes_reverse_queue_too(self):
        """An identity change freezes both legs of a route before any native publication."""
        self.engine.store.enqueue(self.engine.route, 'briar', 'old-peer', 'old peer reply')
        self.engine.radio.key = 'replacement-key'
        await self.engine._drain()
        self.assertFalse(self.engine.active)
        self.assertEqual(self.engine.backend.sent, [])
        self.assertEqual(len(self.engine.store.pending(self.engine.route, 'briar')), 1)

    async def test_removed_contact_pauses_route_without_redirecting_its_queue(self):
        """A different contact with the same name cannot inherit a removed author's queue."""
        route = self.engine.route
        self.engine.store.enqueue(route, 'briar', 'radio', 'original contact only')
        self.engine.contacts = [dict(contactId=2, author=dict(id='author-B', name='Duplicate name'))]
        await self.engine._collect()
        await self.engine._drain()
        self.assertFalse(self.engine.active)
        self.assertEqual(self.engine.backend.sent, [])
        self.assertEqual(len(self.engine.store.pending(route, 'briar')), 1)

    async def test_private_contact_selection_and_start_baseline(self):
        """A selected cryptographic contact excludes equal-name peers and old history."""
        self.engine.contacts = [dict(contactId=1, author=dict(id='author-A', name='Same')),
                                dict(contactId=2, author=dict(id='author-B', name='Same'))]
        self.engine.backend.rows = [dict(id='before', local=False, type='PrivateMessage', text='old history')]
        await self.engine.start_bridge('author-B', 20, 'radio', 'automatic', 60, 'key-A')
        self.assertEqual(self.engine.route.author_id, 'author-B')
        self.engine.backend.rows.append(dict(id='after', local=False, type='PrivateMessage', text='new selected source'))
        await self.engine._collect()
        await self.engine._drain()
        self.assertEqual(self.engine.radio.sent, [(10, 20, 'key-A', 'Same: new selected source')])

    async def test_full_queue_defers_collection_without_losing_later_native_message(self):
        """Collection can resume after pending work drains without wedging the protocol loop."""
        from unittest.mock import patch
        self.engine.backend.rows = [dict(id='one', local=False, type='PrivateMessage', text='one'),
                                    dict(id='two', local=False, type='PrivateMessage', text='two')]
        with patch('route_store.MAX_ITEMS', 1):
            await self.engine._collect()
            first = self.engine.store.pending(self.engine.route, 'radio')[0]
            self.engine.store.transition(self.engine.route, first['operation'], 'complete')
            await self.engine._collect()
            self.assertEqual([r['text'] for r in self.engine.store.pending(self.engine.route, 'radio')], ['Duplicate name: two'])

    async def test_radio_public_wrong_sender_and_changed_key_are_rejected(self):
        """A direct address alone is insufficient: require PKI, selected sender and unchanged key."""
        valid = dict(id=1, **{'from': 20, 'to': 10}, pkiEncrypted=True,
                     decoded=dict(portnum='TEXT_MESSAGE_APP', text='private'))
        for packet in (dict(valid, to=0xffffffff), dict(valid, pkiEncrypted=False), dict(valid, **{'from': 30}),
                       dict(valid, decoded=None), dict(valid, decoded=dict(portnum='TEXT_MESSAGE_APP')),
                       dict(valid, decoded=dict(portnum='TELEMETRY_APP', text='different port'))):
            self.engine._radio_packet(packet)
        await self.engine._collect()
        self.assertEqual(self.engine.store.pending(self.engine.route, 'briar'), [])
        self.engine.radio.key = 'replacement-key'
        self.engine._radio_packet(valid)
        await self.engine._collect()
        self.assertEqual(self.engine.store.pending(self.engine.route, 'briar'), [])
        self.engine.radio.key = 'key-A'
        self.engine._radio_packet(valid)
        await self.engine._collect()
        await self.engine._drain()
        self.assertEqual(self.engine.backend.sent[0][:2], ('author-A', '!00000014: private'))

    async def test_one_shot_drains_only_the_batch_present_at_click(self):
        """Later arrivals remain queued for the next button press, while the original batch completes."""
        self.engine.mode = 'once'
        route = self.engine.route
        self.engine.store.enqueue(route, 'briar', 'first', 'first')
        await self.engine.synchronize_once()
        self.engine.store.enqueue(route, 'briar', 'second', 'second')
        await self.engine._drain()
        self.assertEqual([r[1] for r in self.engine.backend.sent], ['first'])
        await self.engine._drain()
        self.assertEqual([r['text'] for r in self.engine.store.pending(route, 'briar')], ['second'])

    async def test_radio_ack_completes_only_its_original_frozen_queue(self):
        """A late ACK for an old route cannot consume a different conversation's pending message."""
        original = self.engine.route
        self.engine.store.enqueue(original, 'radio', 'first', 'first')
        operation = self.engine.store.pending(original, 'radio')[0]['operation']
        await self.engine._drain()
        self.assertEqual(self.engine.store.routes[original.key]['queue'][0]['state'], 'pending_ack')
        other = Route('other-author', 10, 20, 'key-A')
        self.engine.route = other
        self.engine.active = False
        self.engine.store.enqueue(other, 'radio', 'second', 'second')
        await asyncio.sleep(0)
        self.engine._process_receipts()
        self.assertEqual(self.engine.store.routes[original.key]['queue'], [])
        self.assertEqual(self.engine.store.pending(other, 'radio')[0]['text'], 'second')

    async def test_blocklist_does_not_mutate_administrator_history(self):
        """A key-based forwarding block pauses the route without deleting private messages."""
        self.profile.values['blocked'] = ['author-A']
        self.engine.backend.rows = [dict(id='private', local=False, type='PrivateMessage', text='incoming')]
        await self.engine._collect()
        self.assertFalse(self.engine.active)
        self.assertEqual(self.engine.backend.rows[0]['text'], 'incoming')

    async def test_offline_radio_keeps_message_queued_without_unknown_handoff(self):
        """Lack of a transport must not consume or ambiguously submit the oldest queued message."""
        self.engine.radio.connected = False
        self.engine.store.enqueue(self.engine.route, 'radio', 'incoming', 'waiting')
        await self.engine._drain()
        self.assertEqual(self.engine.store.pending(self.engine.route, 'radio')[0]['text'], 'waiting')
        self.assertEqual(self.engine.radio.sent, [])

    async def test_changed_radio_key_freezes_route_before_handoff(self):
        """A replacement key cannot receive a queue bound to the previous key."""
        self.engine.store.enqueue(self.engine.route, 'radio', 'incoming', 'private')
        self.engine.radio.key = 'replacement-key'
        await self.engine._drain()
        self.assertFalse(self.engine.active)
        self.assertEqual(self.engine.radio.sent, [])
        self.assertEqual(len(self.engine.store.pending(self.engine.route, 'radio')), 1)


    async def test_radio_duplicate_cache_eviction_cannot_replay_polled_forum_history(self):
        """The native cursor stays independent of high-volume radio origin deduplication."""
        state = dict(connected=True, radio_id=10, nodes=[dict(id=20, key='key-A')],
            channels=[dict(index=1, name='MeshChat', fingerprint='channel-key')])
        self.engine.backend.rows = [dict(id='old-post', authorId='author-A', author='A', text='old', local=False)]
        settings = dict(enabled=True, source='forum-A', channel=1, direction='both', mode='automatic', interval=60)
        with patch.object(self.engine.radio, 'snapshot', return_value=state):
            await self.engine.configure_modes(True, settings, start=True, ready_routes=(False, True))
            self.assertTrue(self.profile.values['bridge_modes']['private_enabled'])
            self.assertFalse(self.engine.active)
            self.assertTrue(self.engine.public_bridge.active)
            self.engine.public_bridge.seen.clear()
            await self.engine._collect_public()
            self.assertEqual(len(self.engine.public_bridge.queues[self.engine.public_bridge.scope]), 0)
            self.engine.backend.rows.append(dict(id='new-post', authorId='author-A', author='A', text='new', local=False))
            await self.engine._collect_public()
            self.engine.public_bridge.seen.clear()
            await self.engine._collect_public()
            self.assertEqual(len(self.engine.public_bridge.queues[self.engine.public_bridge.scope]), 1)
            await self.engine.apply_presentation(True, False)
            self.assertTrue(self.engine.public_bridge.active)
            self.assertTrue(self.engine.public_bridge.settings.show_tag)
            self.assertFalse(self.engine.public_bridge.settings.show_nickname)
            self.assertEqual(len(self.engine.public_bridge.queues[self.engine.public_bridge.scope]), 1)

    async def test_private_tags_preserve_admission_presentation_in_all_schedules(self):
        """Private native and radio handoffs both preserve the tags chosen before queueing."""
        for mode in ('automatic', 'interval', 'once'):
            with self.subTest(mode=mode):
                self.engine.store.routes.clear()
                self.engine._baseline.clear()
                self.engine.radio.sent.clear()
                self.engine.backend.sent.clear()
                self.engine.mode = mode
                self.engine._batch = None
                self.engine._last_flush = 100
                self.engine._last_radio_send = 0
                self.engine.backend.rows = [dict(id='old', text='old private', local=False, type='PrivateMessage')]
                await self.engine.apply_presentation(False, False)
                first_packet = dict(id=1, **{'from': 20, 'to': 10}, pkiEncrypted=True,
                                    decoded=dict(portnum=1, text='old packet'))
                self.engine._radio_packet(first_packet)
                await self.engine._collect()
                await self.engine.apply_presentation(True, False)
                self.engine.backend.rows.append(dict(id='new', text='new private', local=False, type='PrivateMessage'))
                self.engine._radio_packet(dict(first_packet, id=2, decoded=dict(portnum=1, text='new packet')))
                await self.engine._collect()
                now = SimpleNamespace(value=100)
                with patch('bridge_engine.time', SimpleNamespace(monotonic=lambda: now.value)):
                    if mode != 'automatic':
                        await self.engine._drain()
                        self.assertFalse(self.engine.radio.sent or self.engine.backend.sent)
                        if mode == 'once':
                            await self.engine.synchronize_once()
                        else:
                            now.value += self.engine.interval
                    await self.engine._drain()
                    now.value += 16
                    await self.engine._drain()
                self.assertEqual([row[3] for row in self.engine.radio.sent], ['old private', '[briar] new private'])
                self.assertEqual([row[1] for row in self.engine.backend.sent], ['old packet', '[meshtastic] new packet'])

    async def test_rapid_presentation_changes_survive_awaited_public_activation(self):
        """The last committed settings win even when a pending native route resumes later."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def state():
            """Pause after the route passed its configuration snapshot but before activation."""
            entered.set()
            await release.wait()
            return dict(connected=True, radio_id=10, channels=[dict(index=1, fingerprint='channel-key')])

        self.engine.public_bridge.state = state
        settings = dict(enabled=True, source='forum-A', channel=1)
        starting = asyncio.create_task(self.engine.configure_modes(False, settings, start=True))
        await asyncio.wait_for(entered.wait(), 2)
        await self.engine.apply_presentation(True, True)
        await self.engine.apply_presentation(False, False)
        await self.engine.apply_presentation(True, False)
        release.set()
        await asyncio.wait_for(starting, 2)
        public = self.engine.public_bridge
        self.assertTrue(public.active)
        self.assertTrue(public.settings.show_tag)
        self.assertFalse(public.settings.show_nickname)
        saved, protected = secure_config.read(self.profile.path)
        self.assertTrue(protected and saved['bridge_modes']['public']['show_tag'])
        self.assertFalse(saved['bridge_modes']['public']['show_nickname'])

    async def test_failed_presentation_save_preserves_live_and_persisted_flags(self):
        """A failed commit must never change either forwarding leg or saved resume settings."""
        await self.engine.apply_presentation(False, True)
        before, _ = secure_config.read(self.profile.path)
        with patch.object(self.profile, 'save', side_effect=OSError('fixture write failure')):
            with self.assertRaises(OSError):
                await self.engine.apply_presentation(True, False)
        self.assertFalse(self.engine.public_bridge.settings.show_tag)
        self.assertTrue(self.engine.public_bridge.settings.show_nickname)
        self.assertEqual(self.profile.values['bridge_modes'], before['bridge_modes'])
        self.assertEqual(self.profile.values['autonomy'], before['autonomy'])


if __name__ == '__main__':
    unittest.main()
