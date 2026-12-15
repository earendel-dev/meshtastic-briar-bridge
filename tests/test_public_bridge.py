"""Exercise real public admission, retained queues, timing and final handoff guards."""
import asyncio
from dataclasses import asdict
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from public_bridge import PublicBridge, PublicSettings, MARKER, split_text, radio_text, channel_rows, create_secondary
from meshtastic.protobuf import channel_pb2


class PublicBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        """Use actual configured-channel protobufs and inert transport boundaries."""
        channel = channel_pb2.Channel(index=1, role=2)
        channel.settings.name = 'MeshChat'
        channel.settings.psk = b'a' * 32
        self.interface = SimpleNamespace(localNode=SimpleNamespace(channels=[channel]))
        self.radio = dict(connected=True, radio_id=10, channels=channel_rows(self.interface))
        self.send_radio, self.send_chat = AsyncMock(), AsyncMock()
        self.blocked = set()
        self.route = PublicBridge('Briar', self.send_radio, self.send_chat,
            self.state, blocked=lambda author: author in self.blocked)
        self.settings = dict(enabled=True, source='forum-A', channel=1, direction='both', mode='automatic', interval=5)
        await self.route.configure(self.settings)

    async def state(self):
        """Return a mutable current radio identity, without any physical connection."""
        return self.radio

    def post(self, identity='post-1', text='\u041f\u0440\u0438\u0432\u0435\u0442 🌍', source='forum-A', local=False):
        """Submit a signed-source text record through the public route's real ingress."""
        return self.route.chat(identity, 'author-A', '\u041c\u0430\u043a\u0441', text, source=source, local=local)

    def packet(self, identity=1, **changes):
        """Construct a channel text packet whose address and port can be varied independently."""
        return dict(id=identity, **{'from': 20}, to=0xffffffff, channel=1,
            decoded=dict(portnum=1, text='Radio text'), **changes)

    async def test_private_wrong_channel_and_service_packets_never_publish(self):
        """Even plausible text inside private, unrelated and service traffic is rejected."""
        for patch in ({'to': 10}, {'channel': 2}, {'pkiEncrypted': True},
                      {'decoded': {'portnum': 2, 'text': 'service'}}, {'id': 0}):
            packet = self.packet(); packet.update(patch)
            self.assertFalse(self.route.radio(packet))
        await self.route.tick()
        self.send_chat.assert_not_called()

    async def test_only_selected_incoming_forum_text_enters_radio_queue(self):
        """Other forums, local administrator posts and duplicate native IDs stay out of RF."""
        self.assertFalse(self.post(source='forum-B'))
        self.assertFalse(self.post(local=True))
        self.assertTrue(self.post())
        self.assertFalse(self.post())
        await self.route.tick()
        self.assertEqual(self.send_radio.await_count, 1)
        frame = self.send_radio.call_args.args[1]
        self.assertEqual(MARKER.sub('', frame), '\u041c\u0430\u043a\u0441: \u041f\u0440\u0438\u0432\u0435\u0442 🌍')

    async def test_mesh_block_retires_queued_sender_without_replay(self):
        """Block queued and new channel messages by node ID, independently of the nickname."""
        self.assertTrue(self.route.radio(self.packet(), 'Old name'))
        self.blocked.add('!00000014')
        self.route.retire_blocked()
        self.assertFalse(self.route.radio(self.packet(2), 'New name'))
        notice, = self.route.review()
        self.assertEqual((notice['state'], notice['direction']), ('blocked', 'chat'))
        self.assertNotIn('preview', notice)
        self.blocked.clear()
        self.assertFalse(self.route.radio(self.packet(), 'New name'))
        await self.route.tick()
        self.send_chat.assert_not_awaited()
        self.assertTrue(self.route.radio(self.packet(3), 'New name'))
        await self.route.tick()
        self.send_chat.assert_awaited_once()

    async def test_block_then_unblock_during_handoff_keeps_guard_revoked(self):
        """An interrupted SDK wait cannot be reauthorized by undoing a user block."""
        self.assertTrue(self.post())
        entered, resumed = asyncio.Event(), asyncio.Event()

        async def paced(_scope, _text, guard):
            """Wait before the simulated SDK write so its exact guard can be checked."""
            entered.set()
            await resumed.wait()
            self.assertFalse(guard())
            raise PermissionError('revoked')

        self.send_radio.side_effect = paced
        task = asyncio.create_task(self.route.tick())
        await entered.wait()
        author = self.route.queues[self.route.scope][0]['author']
        self.blocked.add(author)
        self.route.retire_blocked()
        self.blocked.clear()
        resumed.set()
        with self.assertRaises(PermissionError):
            await task
        self.assertEqual(self.route.review()[0]['state'], 'blocked_uncertain')
        self.assertEqual(self.route.snapshot()['uncertain'], 0)

    async def test_discard_during_another_handoff_prevents_later_submission(self):
        """Discarded rows stay out of a drain that already started."""
        self.assertTrue(self.route.radio(self.packet(1), 'First'))
        self.assertTrue(self.route.radio(self.packet(2), 'Second'))
        entered, resume = asyncio.Event(), asyncio.Event()

        async def submit(_source, _text, _operation, _guard):
            """Hold the first accepted send until the queue review action finishes."""
            entered.set()
            await resume.wait()

        self.send_chat.side_effect = submit
        drain = asyncio.create_task(self.route.tick())
        await entered.wait()
        self.route.queue_action(self.route.review()[1]['reference'], 'discard')
        resume.set()
        await drain
        self.send_chat.assert_awaited_once()
        self.assertEqual(self.route.review(), [])

    async def test_public_queue_rejects_stale_actions_and_keeps_content_out_of_rejections(self):
        """Retry and discard apply to exact rows while oversize input produces metadata only."""
        self.assertFalse(self.post('large', 'x' * 32769))
        self.assertFalse(self.post('large', 'x' * 32769))
        self.assertTrue(self.post('small', 'fixture'))
        self.send_radio.side_effect = OSError('unknown handoff')
        with self.assertRaises(OSError):
            await self.route.tick()
        queued, rejected = self.route.review()
        self.assertEqual(rejected, dict(state='oversize', direction='radio', size=32769))
        self.assertTrue(queued['retry'])
        reference = queued['reference']
        self.route.stop()
        with self.assertRaises(ValueError):
            self.route.queue_action(reference, 'retry')
        await self.route.configure(self.settings)
        self.assertEqual(self.route.queue_action(reference, 'retry')[0]['state'], 'queued')
        with self.assertRaises(ValueError):
            self.route.queue_action(reference, 'retry')
        self.assertEqual(self.route.queue_action(reference, 'discard'), [rejected])
        with self.assertRaises(ValueError):
            self.route.queue_action(reference, 'discard')

    async def test_open_channel_consent_is_bound_to_scope(self):
        """Require explicit consent for default PSKs and invalidate it on audience changes."""
        from public_bridge import PublicChannelConsentRequired, public_channel_consent
        channel = self.interface.localNode.channels[0]
        for psk in (b'', b'\x01', bytes.fromhex('d4f1bb3a20290759f0bcffabcf4e6901')):
            channel.settings.psk = psk
            self.radio['channels'] = channel_rows(self.interface)
            self.assertFalse(self.radio['channels'][0]['shared_secret'])
            with self.assertRaises(PublicChannelConsentRequired):
                await self.route.configure(self.settings)
            approved = dict(self.settings, channel_consent=public_channel_consent(self.settings, self.radio))
            await self.route.configure(approved)
            self.assertTrue(self.route.active)
            with self.assertRaises(PublicChannelConsentRequired):
                await self.route.configure(dict(approved, source='another-source'))
            self.assertFalse(self.route.active)

    async def test_equal_text_with_distinct_native_ids_is_not_deduplicated(self):
        """Content equality is never the duplicate identity."""
        self.assertTrue(self.post('one', 'same'))
        self.assertTrue(self.post('two', 'same'))
        self.assertEqual(len(self.route.queues[self.route.scope]), 2)

    async def test_baseline_does_not_replay_old_forum_history(self):
        """First activation records existing IDs independently of their timestamps."""
        await self.route.configure(self.settings, history=[dict(id='old', authorId='author-A')])
        self.assertFalse(self.post('old'))
        self.assertTrue(self.post('new'))

    async def test_stop_during_awaited_snapshot_prevents_handoff(self):
        """Mode revocation wins over a previously admitted queued message."""
        self.post()
        entered, release = asyncio.Event(), asyncio.Event()
        async def paused():
            """Expose the final SDK-cache await as a deterministic cancellation boundary."""
            entered.set(); await release.wait(); return self.radio
        self.route.state = paused
        task = asyncio.create_task(self.route.tick())
        await entered.wait(); self.route.stop(); release.set(); await task
        self.send_radio.assert_not_called()
        self.assertEqual(len(self.route.queues[self.route.scope]), 1)

    async def test_block_change_is_rechecked_for_already_queued_author(self):
        """Blocking a native author applies to retained messages as well as new arrivals."""
        self.post(); self.blocked.add('author-A')
        await self.route.tick(); self.send_radio.assert_not_called()

    async def test_changed_channel_key_stops_only_this_public_route(self):
        """Equal channel names and indexes cannot relabel old encrypted conversation work."""
        self.post(); self.interface.localNode.channels[0].settings.psk = b'b' * 32
        self.radio['channels'] = channel_rows(self.interface)
        await self.route.tick()
        self.assertFalse(self.route.active); self.send_radio.assert_not_called()

    async def test_packet_cannot_move_between_channel_keys(self):
        """Reject delayed packets from a replaced channel and handle ordinary ID reuse."""
        old_scope = self.route.scope[1:]
        self.assertTrue(self.route.radio(dict(self.packet(), _radio_scope=old_scope)))
        await self.route.tick()
        self.interface.localNode.channels[0].settings.psk = b'b' * 32
        self.radio['channels'] = channel_rows(self.interface)
        await self.route.configure(self.settings)
        self.assertFalse(self.route.radio(dict(self.packet(), _radio_scope=old_scope)))
        self.assertTrue(self.route.radio(dict(self.packet(), _radio_scope=self.route.scope[1:])))
        await self.route.tick()
        self.assertEqual(self.send_chat.await_count, 2)

    async def test_disconnected_radio_preserves_work_and_reconnect_drains(self):
        """A transient transport loss does not consume queued text."""
        self.post(); self.radio['connected'] = False
        await self.route.tick(); self.send_radio.assert_not_called()
        self.radio['connected'] = True; await self.route.tick()
        self.send_radio.assert_awaited_once()

    async def test_one_shot_captures_both_legs_and_excludes_later_arrivals(self):
        """Messages arriving after the button boundary wait for the next explicit batch."""
        await self.route.configure(dict(self.settings, mode='once'))
        self.post('one'); self.route.radio(self.packet())
        await self.route.tick(); self.send_radio.assert_not_called()
        self.route.synchronize_once(); self.post('two')
        await self.route.tick()
        self.assertEqual(self.send_chat.await_count, 1)
        self.assertEqual(self.send_radio.await_count, 1)
        await self.route.tick()
        self.assertEqual(self.send_radio.await_count, 1)
        self.assertEqual(len(self.route.queues[self.route.scope]), 1)

    async def test_tag_switch_preserves_old_queue_bodies_with_all_schedules(self):
        """All schedulers send public work with the presentation it had on admission."""
        for mode in ('automatic', 'interval', 'once'):
            with self.subTest(mode=mode):
                self.route = PublicBridge('Briar', self.send_radio, self.send_chat, self.state)
                self.send_radio.reset_mock()
                self.send_chat.reset_mock()
                self.radio['connected'] = True
                now = SimpleNamespace(value=100)
                with patch('public_bridge.time', SimpleNamespace(monotonic=lambda: now.value)):
                    await self.route.configure(dict(self.settings, mode=mode, show_nickname=False))
                    self.assertTrue(self.post('old-native', 'old public'))
                    old_packet = self.packet(1)
                    old_packet['decoded']['text'] = 'old radio'
                    self.assertTrue(self.route.radio(old_packet, 'peer'))
                    old_rows = list(self.route.queues[self.route.scope])
                    await self.route.configure(dict(self.settings, mode=mode, show_tag=True, show_nickname=False))
                    self.assertEqual(list(self.route.queues[self.route.scope]), old_rows)
                    self.assertTrue(self.post('new-native', 'new public'))
                    new_packet = self.packet(2)
                    new_packet['decoded']['text'] = 'new radio'
                    self.assertTrue(self.route.radio(new_packet, 'peer'))
                    if mode != 'automatic':
                        await self.route.tick()
                        self.send_radio.assert_not_called()
                        self.send_chat.assert_not_called()
                        if mode == 'once':
                            self.route.synchronize_once()
                        else:
                            now.value += 5
                    await self.route.tick()
                    now.value += 16
                    await self.route.tick()
                outbound = [args.args[1] for args in self.send_radio.await_args_list]
                inbound = [args.args[1] for args in self.send_chat.await_args_list]
                self.assertEqual(outbound[0], old_rows[0]['text'])
                self.assertEqual(inbound[0], old_rows[1]['text'])
                self.assertEqual([MARKER.sub('', text) for text in outbound], ['old public', '[briar] new public'])
                self.assertEqual([MARKER.sub('', text) for text in inbound], ['old radio', '[meshtastic] new radio'])

    async def test_direction_changes_do_not_submit_frozen_forbidden_leg(self):
        """Queued chat-to-radio data stays frozen when only radio-to-chat is enabled."""
        self.post()
        await self.route.configure(dict(self.settings, direction='chat'))
        self.route.radio(self.packet()); await self.route.tick()
        self.send_radio.assert_not_called(); self.send_chat.assert_awaited_once()

    async def test_private_priority_does_not_block_incoming_public_publication(self):
        """A private backlog defers public RF work while native public delivery continues."""
        self.post(); self.route.radio(self.packet())
        await self.route.tick(private_pending=True)
        self.send_radio.assert_not_called(); self.send_chat.assert_awaited_once()

    async def test_gateway_envelopes_cannot_be_sent_back_into_radio(self):
        """The portable origin marker survives another gateway's forum synchronization."""
        text = split_text('[Bitchat] Alex: hello', '1' * 24)[0]
        self.assertFalse(self.post(text=text))
        packet = self.packet(); packet['decoded']['text'] = text
        self.assertTrue(self.route.radio(packet))
        self.assertFalse(self.route.radio(packet))
        await self.route.tick()
        self.assertEqual(self.send_chat.await_args.args[1], text)

    async def test_overflow_does_not_consume_unretained_native_identity(self):
        """Backpressure leaves refused posts eligible for a later poll."""
        for index in range(200):
            self.assertTrue(self.post(str(index), 'x'))
        self.assertFalse(self.post('retry', 'x'))
        self.route.queues[self.route.scope].popleft()
        self.assertTrue(self.post('retry', 'x'))

    async def test_uncertain_radio_handoff_is_not_automatically_retried(self):
        """An exception after possible submission cannot amplify into repeated broadcasts."""
        self.post(); self.send_radio.side_effect = ConnectionError('uncertain')
        with self.assertRaises(ConnectionError):
            await self.route.tick()
        await self.route.tick()
        self.assertEqual(self.send_radio.await_count, 1)

    def test_utf8_parts_preserve_text_and_exact_radio_byte_limit(self):
        """Cyrillic and supplementary code points survive fragmentation without replacement."""
        text = '\u041f\u0440\u0438\u0432\u0435\u0442 🌍! ' * 300
        frames = split_text(text, 'a' * 24)
        self.assertTrue(all(len(frame.encode()) <= 220 for frame in frames))
        self.assertEqual(''.join(MARKER.sub('', frame) for frame in frames), text)

    def test_native_text_resembling_legacy_wrappers_is_preserved(self):
        """New plain frames round-trip while existing MB1 presentation remains readable."""
        text = '  [Briar] Text ' + '\u044f 🌍 ' * 260
        frames = split_text(text, 'a' * 24)
        self.assertTrue(all(len(frame.encode()) <= 220 for frame in frames))
        self.assertEqual(''.join(radio_text(frame) for frame in frames), text)
        markers = [MARKER.match(frame).groups() for frame in frames]
        self.assertEqual(markers, [('a' * 24, str(index), str(len(frames)))
                                   for index in range(1, len(frames) + 1)])
        old = split_text('  [Briar] Text', 'b' * 24, label='[Bitchat] ')
        self.assertEqual(radio_text(old[0]), '  [Briar] Text')

    def test_maximum_native_forum_text_reserves_room_for_author_envelope(self):
        """A valid full-size native post must not fail because attribution adds bytes."""
        self.assertTrue(self.post('maximum', '\u044f' * 16384))
        frames = list(self.route.queues[self.route.scope])
        self.assertLessEqual(len(frames), 200)
        self.assertTrue(all(len(row['text'].encode()) <= 220 for row in frames))
        self.assertFalse(self.post('oversize', '\u044f' * 16385))

    def test_inherited_channel_changes_identity_with_primary_key(self):
        """A key inherited by a secondary slot must be part of the forwarding identity."""
        primary = channel_pb2.Channel(index=0, role=1)
        secondary = self.interface.localNode.channels[0]
        secondary.settings.psk = b''
        self.interface.localNode.channels.insert(0, primary)
        primary.settings.psk = bytes([1])
        first = channel_rows(self.interface)[1]
        self.assertFalse(first['shared_secret'])
        primary.settings.psk = b'b' * 32
        second = channel_rows(self.interface)[1]
        self.assertTrue(second['shared_secret'])
        self.assertNotEqual(first['fingerprint'], second['fingerprint'])

    def test_new_channel_never_modifies_primary_or_existing_psk(self):
        """Only a disabled secondary slot is modified after an explicit action."""
        primary = channel_pb2.Channel(index=0, role=1)
        primary.settings.name = 'Primary'; primary.settings.psk = b'primary'
        empty = channel_pb2.Channel(index=2, role=0)
        before = primary.SerializeToString()
        writes = []
        interface = SimpleNamespace(localNode=SimpleNamespace(channels=[primary, empty], writeChannel=writes.append))
        self.assertEqual(create_secondary(interface, 'MeshChat'), 2)
        self.assertEqual(writes, [2]); self.assertEqual(primary.SerializeToString(), before)
        self.assertEqual(len(empty.settings.psk), 32)

    def test_legacy_settings_default_public_off_and_do_not_create_channel(self):
        """Reading a configuration never changes a device."""
        self.assertEqual(asdict(PublicSettings.read(None)), asdict(PublicSettings()))

    async def test_discard_during_automatic_chat_send(self):
        """An automatic drain must skip a discarded waiting message."""
        await self._discard_during_send()

    async def test_discard_during_once_chat_send(self):
        """A button press does not authorize a later discarded item."""
        await self.route.configure(dict(self.settings, mode='once'))
        await self._discard_during_send()

    async def test_discard_during_interval_chat_send(self):
        """Discard takes effect even inside a scheduled batch."""
        await self.route.configure(dict(self.settings, mode='interval'))
        self.route.last_flush -= self.route.settings.interval
        await self._discard_during_send()

    async def test_failed_discard_keeps_armed_item(self):
        """A failed save preserves the item and its original send authorization."""
        await self.route.configure(dict(self.settings, mode='once'))
        self.assertTrue(self.route.radio(self.packet(1)))
        self.route.synchronize_once()
        before = self.route.review()
        with patch.object(self.route, '_save_seen', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.route.queue_action(before[0]['reference'], 'discard')
        self.assertEqual(self.route.review(), before)
        await self.route.tick()
        self.send_chat.assert_awaited_once()
        self.assertEqual(self.route.review(), [])

    async def _discard_during_send(self):
        """Discarding a waiting item during an earlier send must prevent submission."""
        self.assertTrue(self.route.radio(self.packet(1)))
        self.assertTrue(self.route.radio(self.packet(2)))
        if self.route.settings.mode == 'once':
            self.route.synchronize_once()
        first, second = self.route.review()
        entered, release = asyncio.Event(), asyncio.Event()

        async def paused(source, text, operation, guard):
            """Hold the first handoff while the operator confirms discard."""
            self.assertTrue(guard())
            entered.set()
            await release.wait()

        self.send_chat.side_effect = paused
        worker = asyncio.create_task(self.route.tick())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            current, waiting = self.route.review()
            self.assertEqual(current['reference'], first['reference'])
            self.assertFalse(current['discard'])
            self.assertTrue(waiting['discard'])
            self.assertEqual(self.route.queue_action(second['reference'], 'discard'), [current])
        finally:
            release.set()
            result, = await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), 2)
        self.assertEqual(self.send_chat.await_count, 1, repr(result))
        self.assertIsNone(result)
        self.assertEqual(self.route.review(), [])


if __name__ == '__main__':
    unittest.main()
