"""Coordinate independent Briar administrator views and one source-bound PKI radio route."""
from __future__ import annotations

import asyncio
import contextlib
from copy import deepcopy
from dataclasses import asdict, replace
import threading
import time

from briar_backend import BackendError, BriarBackend
from briar_tor import BriarTor
from message_attribution import mesh_text, radio_text
from radio_client import RadioClient, owned_call, public_key, search_ble, search_serial, search_wifi
from route_store import Route, RouteStore
from tor_updates import TorUpdater


class BridgeEngine:
    """Run every mutable protocol action on one event loop, outside the Qt thread."""

    def __init__(self, root, profile, publish, journal):
        """Bind a profile and typed event sinks without starting network transports."""
        self.root, self.profile = root, profile
        self.publish, self.journal = publish, journal
        self.updater = TorUpdater(lambda kind, event: self.publish(dict(kind='update', **event)),
                                  root=profile.directory / 'TorComponents')
        self.backend = BriarBackend(root, profile.account, self.updater.selected_assets)
        self.tor = BriarTor(self.backend)
        self.tor.allowed = profile.values.get('internet', True)
        self.radio = None
        self.store = RouteStore(profile.directory / 'profile.history', profile.path)
        self.store.recover()
        self.status = {}
        self.contacts = []
        self.sources = dict(forum=[], blog=[])
        self.route = None
        self.direction, self.mode, self.interval = 'both', 'automatic', 60
        self.active = False
        self.closed = False
        self._task = None
        self._baseline = set()
        self._radio_queue = asyncio.Queue(maxsize=1000)
        self._collect_radio_first = False
        self._pending_radio_packet = None
        self._radio_input_dropped = 0
        self._radio_input_overflow_reported = float('-inf')
        self._ingress_slots = threading.BoundedSemaphore(256)
        self._ingress_lock = threading.Lock()
        self._ingress_dropped = 0
        self._ack_queue = asyncio.Queue(maxsize=1000)
        self._pending_ack = None
        self._last_radio_send = 0
        self._last_flush = 0
        self._once = False
        self._batch = None
        self._radio_retry = 0
        self._monitor_task = None
        self._radio_state = dict(connected=False, nodes=[], channels=[], statistics={}, metrics={})
        self._native_available = False
        self._supervision_changed = asyncio.Event()
        self._retry_delay = 1
        self._selection = None
        self._active_radio_profile = None
        self._operation = asyncio.Lock()
        self._auto_update_checked = False
        self._auto_update_task = None
        self._events_task = None
        self._backend_retry = 0
        self._backend_delay = 1
        self._native_diag_sequence = 0
        from public_bridge import PublicBridge
        self.public_bridge = PublicBridge('Briar', self._public_send_radio, self._public_send_chat,
            self._public_state, self._public_log, self._public_author_blocked)
        self.public_bridge.open_storage(profile.directory / 'public.seen', profile.path, retain_queue=True)
        self._modes_started = False
        self._mode_epoch = 0
        self._public_task = None
        self._public_baseline = set()
        self._public_authors = {}
        from bridge_supervision import RemoteHeartbeat
        self.supervisor = RemoteHeartbeat('Briar', profile.values.get('autonomy'))
        self._resume_pending = self.supervisor.value['resume'] and self.supervisor.value['was_running']
        self._restore_task = None

    async def start(self):
        """Start the native client offline, independently of the forwarding switch."""
        self.status = await self._open_backend()
        loop = asyncio.get_running_loop()

        def received(packet):
            """Transfer a bounded radio event from the SDK reader to its single owner loop."""
            if self.closed:
                return
            route = self.route
            if not self.active or self.route is not route:
                route = None
            public_epoch = self.public_bridge.epoch
            if not self.public_bridge.active:
                public_epoch = None
            if not self._ingress_slots.acquire(blocking=False):
                with self._ingress_lock:
                    self._ingress_dropped += 1
                return
            try:
                loop.call_soon_threadsafe(self._deliver_packet, packet, route, public_epoch)
            except RuntimeError:
                self._ingress_slots.release()

        self.radio = RadioClient(received)
        self._native_available = True
        self._monitor_task = asyncio.create_task(self._monitor_links())
        self._restore_task = asyncio.create_task(self._restore_bridge_loop())
        self.journal('client_started')
        self._task = asyncio.create_task(self._run())
        self._events_task = asyncio.create_task(self._events())
        self._public_task = asyncio.create_task(self._run_public())
        return self.status

    async def _open_backend(self):
        """Refuse unexpected account replacement across normal reconnects and application launches."""
        values = self.profile.values
        password, previous = self.profile.account_credentials()
        migration = dict(previous_password=previous) if previous is not None else {}
        expected = values.get('author_id')
        try:
            status = await self.backend.start(values['nickname'], password,
                lan=values.get('lan', True), bluetooth=values.get('bluetooth', True),
                internet=values.get('internet', True), expected_author=expected, **migration)
        except BackendError as error:
            if str(error) == 'account_identity_changed':
                self.active = False
                self.public_bridge.stop()
            raise
        self._native_diag_sequence = 0
        try:
            if expected is not None and expected != status['authorId']:
                raise BackendError('account_identity_changed')
            if expected is None:
                values['author_id'] = status['authorId']
                try:
                    self.profile.save()
                except Exception:
                    values.pop('author_id', None)
                    raise
            self.profile.confirm_account_password(password)
        except BaseException:
            self.active = False
            await self.backend.stop()
            raise
        return status

    async def _recover_backend(self):
        """Restart the same encrypted account with bounded backoff and explicit Tor permission."""
        if not self.supervisor.value['watchdog']:
            self._backend_delay = min(300, max(5, self._backend_delay * 2))
            return
        if self.closed or time.monotonic() < self._backend_retry:
            return
        async with self._operation:
            try:
                with contextlib.suppress(Exception):
                    await self.tor.disconnect(retain_permission=True)
                await self.backend.stop()
                self.status = await self._open_backend()
                if self.tor.enabled:
                    await self.tor.connect(self.profile.values.get('tor_transport', 'auto'),
                                           self.profile.values.get('tor_bridges', []))
                self.journal('native_client_reconnected')
            except asyncio.CancelledError:
                raise
            except Exception:
                self.journal('native_client_reconnect_failed')
            finally:
                self._backend_retry = time.monotonic() + self._backend_delay
                self._backend_delay = min(300, self._backend_delay * 2)

    async def _events(self):
        """Receive actual arrivals independently of remote message timestamps and visible tabs."""
        delay = 1
        while not self.closed:
            try:
                async for event in self.backend.events():
                    delay = 1
                    if event.get('name') != 'ConversationMessageReceivedEvent':
                        continue
                    data = event.get('data', {})
                    if data.get('type') != 'PrivateMessage' or data.get('local') is not False:
                        continue
                    self.publish(dict(kind='private_arrival'))
                    route, epoch = self.route, self._mode_epoch
                    identity, contact_id = data.get('id'), data.get('contactId')
                    if (not self.active or route is None or route.kind != 'private' or route.conversation_id
                            or self.direction not in ('both', 'radio')
                            or not isinstance(identity, str) or not 1 <= len(identity) <= 128
                            or type(contact_id) is not int or contact_id < 1):
                        continue
                    async with self._operation:
                        if (self.closed or not self.active or self.route is not route or self._mode_epoch != epoch
                                or identity in self._baseline):
                            continue
                        contact = next((r for r in self.contacts if r['author']['id'] == route.author_id
                                        and r['contactId'] == contact_id), None)
                        if contact is None:
                            continue
                        rows = await self.backend.read_private(contact, identity)
                        if (self.closed or not self.active or self.route is not route or self._mode_epoch != epoch
                                or identity in self._baseline):
                            continue
                        for row in rows:
                            if row.get('id') == identity and self._source_eligible(route, row):
                                if self._retain(route, 'radio', identity, row['text'], row.get('authorId')):
                                    self._baseline.add(identity)
                                break
            except asyncio.CancelledError:
                raise
            except Exception:
                self.journal('native_events_reconnecting')
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)

    def _radio_packet(self, packet, *, public=True, private=True):
        """Bound inbound radio work without blocking the SDK callback thread."""
        if not isinstance(packet, dict) or not isinstance(packet.get('decoded'), dict):
            return
        if self.supervisor.receive(packet):
            return
        if self.closed:
            return
        if public:
            sender = next((row.get('name', '') for row in getattr(self, '_radio_nodes', ())
                if row['id'] == packet.get('from')), '')
            self.public_bridge.radio(packet, sender)
        if private:
            route = self.route
            if (not self.active or route is None or packet.get('to') != route.radio_id
                    or packet.get('from') != route.peer_id or packet.get('pkiEncrypted') is not True
                    or ('publicKey' in packet and public_key(packet['publicKey']) != route.peer_key)
                    or type(packet.get('id')) is not int or not 0 < packet['id'] <= 0xffffffff):
                return
            text = mesh_text(packet)
            try:
                size = len(text.encode('utf-8'))
            except UnicodeEncodeError:
                return
            if not 0 < size <= 4096:
                return
            try:
                self._radio_queue.put_nowait({'id': packet['id'], 'from': packet['from'], 'to': packet['to'],
                                              'pkiEncrypted': True, 'decoded': {'text': text}})
            except asyncio.QueueFull:
                self._record_radio_drops(1)

    def _deliver_packet(self, packet, route, public_epoch):
        """Release one ingress slot even if processing rejects the packet."""
        try:
            if not self.closed:
                self._radio_packet(packet, private=route is not None and route is self.route,
                                   public=public_epoch == self.public_bridge.epoch)
        finally:
            self._ingress_slots.release()

    def _record_radio_drops(self, dropped):
        """Aggregate dropped events without queuing a Qt update for every overflow."""
        self._radio_input_dropped += dropped
        now = time.monotonic()
        if now - self._radio_input_overflow_reported >= 5:
            self._radio_input_overflow_reported = now
            self.journal('radio_input_overflow')

    async def _run(self):
        """Refresh contact state, collect selected-route messages and own radio recovery."""
        tick = 0
        while not self.closed:
            try:
                self.status = await self.backend.request('GET', 'bridge/status')
                self._native_available = True
                diagnostics = await self.backend.request('GET', 'bridge/diagnostics')
                for entry in diagnostics['events']:
                    if entry['sequence'] > self._native_diag_sequence:
                        self.journal('native_' + entry['code'])
                self._native_diag_sequence = diagnostics['sequence']
                self._backend_delay = 1
                self.contacts = await self.backend.request('GET', 'contacts')
                if tick % 3 == 0:
                    self.sources = dict(forum=await self.backend.request('GET', 'forums'),
                                        blog=await self.backend.request('GET', 'bridge/blogs'))
                pending = await self.backend.request('GET', 'contacts/add/pending')
                async with self._operation:
                    self._process_receipts()
                    if self.active:
                        await self._collect()
                        if self.active:
                            await self._drain()
                radio_state = dict(self._radio_state)
                self._radio_nodes = radio_state['nodes']
                if (self.tor.state['status'] == 'connected' and not self._auto_update_checked
                        and self.profile.values.get('tor_auto_update', True)):
                    self._auto_update_checked = True
                    self._auto_update_task = asyncio.create_task(self._automatic_update())
                self.publish(dict(kind='state', client=self.status, contacts=self.contacts,
                    pending=pending, sources=self.sources, tor=dict(self.tor.state), radio=radio_state,
                    public_authors=dict(self._public_authors),
                    update_socks_port=getattr(self.backend, 'socks_port', 0) if self.tor.state['status'] == 'connected' else 0,
                    supervision=self.supervisor.snapshot(),
                    bridge=dict(active_profile=deepcopy(self._active_radio_profile), resume_pending=self._resume_pending, active=self.active or self.public_bridge.active, private_active=self.active,
                                public_active=self.public_bridge.active, public_settings=asdict(self.public_bridge.settings),
                                modes_started=self._modes_started, route=asdict(self.route) if self.route else None,
                                direction=self.direction, mode=self.mode, interval=self.interval,
                                **self._queue_status())))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # Native exception strings may contain contact names or paths.
                self.journal('engine_cycle_failed', type(error).__name__)
                if isinstance(error, BackendError) and str(error) in (
                        'backend_unavailable', 'local_api_request_failed'):
                    self._native_available = False
                    await self._recover_backend()
                    self._supervision_changed.clear()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._supervision_changed.wait(), timeout=self._backend_delay)
            tick += 1
            await asyncio.sleep(1)

    def _queue_status(self):
        """Count waiting work separately from retained uncertainty and completed history."""
        with self._ingress_lock:
            dropped, self._ingress_dropped = self._ingress_dropped, 0
        if dropped:
            self._record_radio_drops(dropped)
        rows = self.store.routes.get(self.route.key, {}).get('queue', []) if self.route else []
        public = self.public_bridge.snapshot()
        return dict(queued=sum(row.get('state') in ('queued', 'handoff', 'pending_ack') for row in rows) + self._radio_queue.qsize(),
            private_uncertain=sum(row.get('state') == 'uncertain' for row in rows),
            input_dropped=self._radio_input_dropped, public_queued=public['queued'], public_state=public)

    async def _monitor_links(self):
        """Supervise radio independently of native Core or remote PONG availability."""
        tick = 0
        while not self.closed:
            try:
                state = await owned_call(self.radio.snapshot)
                if tick % 6 == 0 or not state.get('connected'):
                    await self._radio_health()
                self._radio_state = await owned_call(self.radio.snapshot)
                if self._radio_state.get('connected'):
                    await owned_call(self.radio.supervise, self.supervisor)
                else:
                    self.supervisor.tick(None)
                self.publish(dict(kind='health', radio=dict(self._radio_state),
                    supervision=self.supervisor.snapshot(), queue_state=self._queue_status(), resume_pending=self._resume_pending, native_available=self._native_available))
            except asyncio.CancelledError:
                raise
            except Exception:
                self.journal('radio_monitor_failed')
            tick += 1
            await asyncio.sleep(5)

    async def _automatic_update(self):
        """Check signed component updates only after an explicit Tor connection succeeds."""
        try:
            await self.updater.check(f'127.0.0.1:{self.backend.socks_port}')
        except asyncio.CancelledError:
            raise
        except Exception:
            self.journal('operation_failed')

    async def _radio_health(self):
        """Keep recovery single-owned with bounded backoff and no mesh keepalive broadcasts."""
        async with self._operation:
            await self._radio_health_owned()

    async def _radio_health_owned(self):
        """Perform one liveness or recovery step while owning radio selection changes."""
        state = await owned_call(self.radio.snapshot)
        if not self.supervisor.value['watchdog']:
            return
        if state['connected']:
            try:
                await owned_call(self.radio.heartbeat)
            except Exception:
                await owned_call(self.radio.close_transport, True)
                self.journal('radio_connection_lost')
                return
            self._retry_delay = 1
        elif self._selection and time.monotonic() >= self._radio_retry:
            try:
                if getattr(self.radio, 'interface', None) is not None:
                    await owned_call(self.radio.close_transport, True)
                await owned_call(self.radio.connect, self._selection)
                self.journal('radio_reconnected')
                self._retry_delay = 1
            except Exception:
                self.journal('radio_reconnect_failed')
                self._radio_retry = time.monotonic() + self._retry_delay
                self._retry_delay = min(300, self._retry_delay * 2)

    async def search(self, kind):
        """Stop this tab's route and release its radio before changing discovery transport."""
        if kind not in ('wifi', 'ble', 'serial'):
            raise ValueError('Unsupported search')
        await self.clear_radio()
        self.journal('radio_search_started', kind)
        if kind == 'wifi':
            rows = await search_wifi((), lambda row: self.publish(dict(kind='radio_discovered', device=row)))
        elif kind == 'ble':
            rows = await search_ble(lambda row: self.publish(dict(kind='radio_discovered', device=row)))
        elif kind == 'serial':
            rows = await asyncio.to_thread(search_serial)
        else:
            raise ValueError('Unsupported search')
        self.journal('radio_search_finished', kind)
        return rows

    async def select_radio(self, selection, *, restoring=False, epoch=None):
        """Stop forwarding before changing the selected transport or its node identities."""
        if epoch is None:
            self._mode_epoch += 1
            epoch = self._mode_epoch
        if not restoring:
            self._resume_pending = False
        self.active = False
        self._modes_started = False
        self.public_bridge.stop()
        if not restoring:
            await self._persist_resume(False)
        async with self._operation:
            if self.closed or epoch != self._mode_epoch or (restoring and not self._resume_pending):
                raise ValueError('Radio selection superseded')
            self.active = False
            self.public_bridge.stop()
            self._selection = dict(selection)
            self._active_radio_profile = None
            self.profile.values['radio'] = self._selection
            self.profile.save()
            state = await owned_call(self.radio.connect, selection)
            if self.closed or epoch != self._mode_epoch or (restoring and not self._resume_pending):
                raise ValueError('Radio selection superseded')
            self.journal('radio_selected')
            return state

    async def clear_radio(self):
        """Clear explicit radio selection so recovery cannot resurrect an unchecked device."""
        self._resume_pending = False
        self.active = False
        self._mode_epoch += 1
        self._modes_started = False
        self.public_bridge.stop()
        async with self._operation:
            self.active = False
            self.public_bridge.stop()
            self._selection = None
            self._active_radio_profile = None
            await self._persist_resume(False)
            await owned_call(self.radio.close_transport)
            self.profile.values['radio'] = None
            self.profile.save()

    async def start_bridge(self, author_id, peer_id, direction, mode, interval, expected_peer_key, source_kind='private'):
        """Bind one authenticated private contact and baseline its pre-activation history."""
        epoch = self._mode_epoch
        self.active = False
        async with self._operation:
            if self.closed or epoch != self._mode_epoch:
                return
            if direction not in ('both', 'briar', 'radio') or mode not in ('automatic', 'interval', 'once'):
                raise ValueError('Invalid bridge settings')
            if type(peer_id) is not int or not 0 < peer_id < 0xffffffff:
                raise ValueError('A private radio recipient is required')
            if not 5 <= int(interval) <= 3600:
                raise ValueError('Invalid interval')
            if source_kind != 'private':
                raise ValueError('Only a private Briar contact can be bridged')
            contact = next((r for r in self.contacts if r['author']['id'] == author_id), None)
            state = await owned_call(self.radio.snapshot)
            if state.get('radio_id') == peer_id:
                raise ValueError('Select a remote private radio recipient')
            if self._active_radio_profile:
                from bridge_supervision import validate_profile
                validate_profile(state, self._active_radio_profile, private=True)
            node = next((r for r in state['nodes'] if r['id'] == peer_id), None)
            if (contact is None
                    or author_id in self.profile.values.get('blocked', []) or not state['connected'] or not node or not node['key']):
                raise ValueError('Endpoints unavailable or blocked')
            if node['key'] != expected_peer_key:
                raise ValueError('Radio identity changed during selection')
            route = Route(author_id, state['radio_id'], node['id'], node['key'])
            rows = await self._read_route_rows(route, required=True)
            if self.closed or epoch != self._mode_epoch or author_id in self.profile.values.get('blocked', []):
                return
            self.route = route
            self._baseline = {r['id'] for r in rows}
            self.direction, self.mode, self.interval = direction, mode, int(interval)
            self._last_flush = time.monotonic()
            self._once = False
            self._batch = None
            while not self._radio_queue.empty():
                self._radio_queue.get_nowait()
            self._pending_radio_packet = None
            self.profile.values['route'] = dict(**asdict(self.route), direction=direction, mode=mode, interval=int(interval))
            self.profile.values.setdefault('bridge_modes', {})['private'] = dict(direction=direction, mode=mode, interval=int(interval))
            self.profile.save()
            self.active = True
            self._modes_started = True
            self.journal('bridge_started')
            await self._persist_resume(True)

    async def delete_contact(self, contact):
        """Revoke this source before asking Core to remove the exact displayed contact identity."""
        author = contact['key']
        if self.route is not None and self.route.author_id == author:
            self.active = False
        async with self._operation:
            if self.closed:
                raise ValueError('Client closed')
            removed = await self.backend.request('POST', 'bridge/contacts/delete',
                                                 dict(contactId=contact['contactId'], key=author))
            if not isinstance(removed, dict) or removed.get('deleted') is not True:
                raise ValueError('Contact deletion was not confirmed')
            if self.route is not None and self.route.author_id == author:
                self.active = False
                self.route = None
                self._batch = None
                self._baseline.clear()
                self.profile.values['route'] = None
                self.profile.save()
            self.public_bridge.retire_blocked()
            self.profile.values['blocked'] = [key for key in self.profile.values.get('blocked', []) if key != author]
            supervision = deepcopy(self.supervisor.value)
            resume = supervision['resume_route']
            if resume.get('args') and resume['args'][0] == author:
                resume.update(private=False, args=None)
                resume.get('profile', {}).update(peer=0, peer_key='')
                if not resume.get('public', {}).get('enabled'):
                    supervision['was_running'] = False
                    self._resume_pending = False
                self.profile.values['autonomy'] = supervision
                self.supervisor.configure(supervision)
            self.profile.save()
            self.contacts = [row for row in self.contacts if row['author']['id'] != author]
            self.journal('contact_removed')
            return dict(deleted=True)

    async def delete_older_contacts(self, requested, cutoff):
        """Revalidate the confirmed saved identities and dates against the native contact book."""
        from contact_retention import older_contact
        live = {row['key']: row for row in await self.backend.request('GET', 'bridge/contacts')}
        deleted = []
        keys = set()
        for shown in requested:
            key = shown['key']
            current = live.get(key)
            if (key in keys or not current or current['contactId'] != shown['contactId']
                    or current.get('added_at') != shown.get('added_at')
                    or not older_contact(current.get('added_at'), cutoff)):
                continue
            keys.add(key)
            try:
                await self.delete_contact(current)
            except (BackendError, OSError, ValueError, RuntimeError) as error:
                self.journal('contact_remove_failed', type(error).__name__)
            else:
                deleted.append(key)
        return dict(deleted=deleted, failed=len(requested) - len(deleted))

    async def stop_bridge(self):
        """Pause forwarding while leaving the native administrator client connected."""
        self._resume_pending = False
        self.public_bridge.stop()
        self._mode_epoch += 1
        self._modes_started = False
        self.active = False
        await self._persist_resume(False)
        async with self._operation:
            self.active = False
            self.journal('bridge_stopped')

    async def _collect(self, *, radio_limit=32):
        """Collect one source namespace and its PKI peer without crossing administrator chats."""
        route = self.route
        count = self._radio_queue.qsize() + (self._pending_radio_packet is not None)
        if route.kind != 'private' or route.conversation_id or route.author_id in self.profile.values.get('blocked', []):
            self.active = False
            self.journal('route_blocked')
            return
        rows = await self._read_route_rows(route) if self.direction in ('both', 'radio') else []
        if not self.active:
            return
        previous_size = len(self.store.routes.get(route.key, {}).get('queue', ()))
        if self._collect_radio_first:
            await self._collect_radio_packets(route, min(count, radio_limit))
            self._collect_briar_rows(route, rows)
        else:
            self._collect_briar_rows(route, rows)
            await self._collect_radio_packets(route, min(count, radio_limit))
        if count and rows and len(self.store.routes.get(route.key, {}).get('queue', ())) > previous_size:
            self._collect_radio_first = not self._collect_radio_first

    def _collect_briar_rows(self, route, rows):
        """Advance past collected rows only, leaving full-queue work eligible on the next pass."""
        if not self.active:
            return
        for row in rows:
            if row['id'] in self._baseline:
                continue
            if self._source_eligible(route, row) and not self._retain(route, 'radio', row['id'], row['text'], row.get('authorId')):
                break
            self._baseline.add(row['id'])
        if len(self._baseline) > 2000:
            self._baseline.intersection_update(row['id'] for row in rows[-1000:])

    async def _collect_radio_packets(self, route, count):
        """Process one bounded slice against a single current SDK identity snapshot."""
        if not count or not self.active:
            return
        radio = await owned_call(self.radio.snapshot)
        if not self.active:
            return
        peer = next((row for row in radio['nodes'] if row['id'] == route.peer_id), None)
        for _ in range(count):
            if self._pending_radio_packet is None:
                self._pending_radio_packet = self._radio_queue.get_nowait()
            packet = self._pending_radio_packet
            if (self.direction in ('both', 'briar') and packet.get('from') == route.peer_id
                    and packet.get('to') == route.radio_id and packet.get('pkiEncrypted') is True
                    and radio.get('radio_id') == route.radio_id and peer is not None
                    and peer['key'] == route.peer_key and packet.get('id')):
                if not self._retain(route, 'briar', str(packet['id']), packet['decoded']['text'], nickname=peer.get('name') or f'!{route.peer_id:08x}'):
                    return
            self._pending_radio_packet = None

    async def _read_route_rows(self, route, message_id=None, *, required=False):
        """Use source-bound native reads, never search messages by a mutable display name."""
        try:
            if route.kind != 'private' or route.conversation_id:
                raise ValueError('Unsupported forwarding source')
            contact = next((r for r in self.contacts if r['author']['id'] == route.author_id), None)
            if contact is None:
                raise BackendError('local_api_http_404')
            return await self.backend.read_private(contact, message_id)
        except BackendError as error:
            if str(error) != 'local_api_http_404':
                raise
            self.active = False
            self.journal('route_source_unavailable')
            if required:
                raise
            return []

    def _source_eligible(self, route, row):
        """Admit incoming private text from the selected, unblocked authenticated contact."""
        return (route.kind == 'private' and bool(row.get('text'))
                and row.get('local') is False and row.get('type') == 'PrivateMessage'
                and route.author_id not in self.profile.values.get('blocked', []))

    def _retain(self, route, direction, message_id, text, source_author=None, *, nickname=''):
        """Format a new private text once before retaining its retry identity."""
        from message_attribution import forwarded_message
        from public_bridge import PublicSettings
        if direction == 'radio':
            nickname = next((contact['author'].get('name') for contact in self.contacts
                             if contact['author']['id'] == route.author_id), '') or ''
        settings = PublicSettings.read(self.profile.values.get('bridge_modes', {}).get('public'))
        text = forwarded_message(text, 'Briar' if direction == 'radio' else 'Meshtastic',
                                 nickname, settings, limit=220 if direction == 'radio' else None)
        if not text:
            return True
        try:
            self.store.enqueue(route, direction, message_id, text, source_author)
        except OverflowError:
            self.journal('forwarding_queue_full')
            return False
        return True

    async def _drain(self):
        """Forward bounded work with durable retry IDs and conservative radio handoff semantics."""
        route = self.route
        if not self.active or route is None:
            return
        if route.kind != 'private' or route.conversation_id:
            self.active = False
            self.journal('route_source_unavailable')
            return
        radio_state = await owned_call(self.radio.snapshot)
        if not self.active or self.route != route or not radio_state['connected']:
            return
        peer = next((node for node in radio_state['nodes'] if node['id'] == route.peer_id), None)
        if radio_state.get('radio_id') != route.radio_id or (peer is not None and peer['key'] != route.peer_key):
            self.active = False
            self.journal('route_identity_changed')
            return
        if peer is None:
            return
        if self._batch is not None:
            pending = {row['operation'] for direction in ('briar', 'radio')
                       for row in self._pending_forward(route, direction)}
            self._batch.intersection_update(pending)
            if not self._batch:
                self._batch = None
                self._last_flush = time.monotonic()
                return
        if not self._schedule_ready():
            return
        if self.mode == 'interval' and self._batch is None:
            self._batch = {r['operation'] for direction in ('briar', 'radio')
                           for r in self._pending_forward(route, direction)}
        contact = next((r for r in self.contacts if r['author']['id'] == route.author_id), None)
        if route.kind == 'private' and contact is None:
            self.active = False
            self.journal('route_source_unavailable')
            return
        for row in self._pending_forward(route, 'briar')[:5]:
            if not self.active or self.route is not route:
                return
            if self._batch is not None and row['operation'] not in self._batch:
                continue
            text = radio_text(row['text'])
            state = 'complete'
            if text.strip():
                try:
                    await self.backend.send_private(contact, text, row['operation'])
                except BackendError as error:
                    if str(error) == 'local_api_http_404':
                        self.active = False
                        self.journal('route_source_unavailable')
                        return
                    if str(error) not in ('local_api_http_400', 'local_api_http_409'):
                        raise
                    # A pre-upgrade native receipt can already own this ID with wrapped text.
                    if str(error) != 'local_api_http_409' or text == row['text']:
                        state = 'failed'
                        self.journal('native_private_rejected')
                else:
                    self.journal('forwarded_to_briar')
            self.store.transition(route, row['operation'], state)
            if self._batch is not None:
                self._batch.discard(row['operation'])
        rows = self._pending_forward(route, 'radio')
        if self._batch is not None:
            rows = [row for row in rows if row['operation'] in self._batch]
        if self.active and rows and time.monotonic() - self._last_radio_send >= 15:
            radio = await owned_call(self.radio.snapshot)
            # Stop or author blocking may arrive while the SDK snapshot is awaited.
            eligible = {item['operation'] for item in self._pending_forward(route, 'radio')}
            if not self.active or self.route != route or rows[0]['operation'] not in eligible:
                return
            if not radio['connected']:
                return
            peer = next((node for node in radio['nodes'] if node['id'] == route.peer_id), None)
            if peer is None:
                return
            if radio.get('radio_id') != route.radio_id or peer['key'] != route.peer_key:
                self.active = False
                self.journal('route_identity_changed')
                return
            if radio.get('statistics', {}).get('channel_utilization_percent', 0) >= 40:
                return
            row = rows[0]
            text = radio_text(row['text'])
            if not text.strip():
                self.store.transition(route, row['operation'], 'complete')
                if self._batch is not None:
                    self._batch.discard(row['operation'])
            elif len(text.encode()) > 220:
                self.store.transition(route, row['operation'], 'failed')
                if self._batch is not None:
                    self._batch.discard(row['operation'])
                self.journal('radio_message_too_large')
            else:
                self.store.transition(route, row['operation'], 'handoff')
                loop = asyncio.get_running_loop()
                operation = row['operation']

                def acknowledged(packet, selected=route, token=operation):
                    """Marshal the SDK routing result back to its original conversation scope."""
                    routing = packet.get('decoded', {}).get('routing') if isinstance(packet, dict) else None
                    if isinstance(routing, dict):
                        okay = routing.get('errorReason', 'NONE') in ('NONE', 0)
                        loop.call_soon_threadsafe(self._radio_ack, selected, token, okay)

                try:
                    self.radio.private_guard = lambda: (self.active and self.route == route
                        and self.direction in ('both', 'radio')
                        and route.author_id not in self.profile.values.get('blocked', []))
                    await owned_call(self.radio.send_private, route.radio_id, route.peer_id, route.peer_key, text, acknowledged)
                except Exception:
                    self.store.transition(route, row['operation'], 'uncertain')
                    raise
                self.store.transition(route, row['operation'], 'pending_ack')
                if self._batch is not None:
                    self._batch.discard(row['operation'])
                self._last_radio_send = time.monotonic()
                self.journal('radio_handoff')
        if self._batch is not None and not self._batch:
            self._batch = None
            self._last_flush = time.monotonic()

    def _radio_ack(self, route, operation, okay):
        """Bound callback traffic while retaining its immutable route identity."""
        if not self.closed:
            try:
                self._ack_queue.put_nowait((route, operation, okay))
            except asyncio.QueueFull:
                self.journal('radio_ack_overflow')

    def _process_receipts(self):
        """Commit actual ACK/NAK outcomes even when their route is frozen or stopped."""
        while self._pending_ack is not None or not self._ack_queue.empty():
            if self._pending_ack is None:
                self._pending_ack = self._ack_queue.get_nowait()
            route, operation, okay = self._pending_ack
            row = next((r for r in self.store.routes.get(route.key, {}).get('queue', [])
                        if r['operation'] == operation), None)
            if row is not None and row['state'] in ('pending_ack', 'uncertain'):
                self.store.transition(route, operation, 'complete' if okay else 'failed')
                self.journal('radio_acknowledged' if okay else 'radio_rejected')
            self._pending_ack = None
        self.store.expire_handoffs(time.time())

    async def synchronize_once(self):
        """Arm one explicit drain without changing the selected route or continuous client."""
        if not self.active:
            raise ValueError('Bridge stopped')
        async with self._operation:
            if not self.active:
                raise ValueError('Bridge stopped')
            await self._collect(radio_limit=self._radio_queue.maxsize + 1)
            if not self.active:
                raise ValueError('Route unavailable')
            self._batch = {r['operation'] for direction in ('briar', 'radio')
                           for r in self._pending_forward(self.route, direction)}

    def _schedule_ready(self):
        """A captured batch stays eligible until drained, even between intervals."""
        if self._batch is not None:
            return True
        if self.mode == 'interval':
            return time.monotonic() - self._last_flush >= self.interval
        return self.mode != 'once'

    def _private_radio_ready(self):
        """Reserve priority only for a private operation eligible on this cycle."""
        if (not self.active or not self.route or not self._schedule_ready()
                or time.monotonic() - self._last_radio_send < 15):
            return False
        return any(self._batch is None or row['operation'] in self._batch
                   for row in self._pending_forward(self.route, 'radio'))

    def _pending_forward(self, route, direction):
        """Keep disabled-direction messages frozen when an existing route is restarted."""
        blocked = self.profile.values.get('blocked', [])
        if route.kind != 'private' or route.conversation_id or route.author_id in blocked:
            return []
        if direction == 'briar':
            if self.direction not in ('both', 'briar'):
                return []
        elif self.direction not in ('both', 'radio'):
            return []
        rows = self.store.pending(route, direction)
        if direction == 'radio':
            rows = [row for row in rows if row.get('source_author', route.author_id) not in blocked]
        return rows

    async def queue_snapshot(self):
        """Expose only the configured cryptographic route's retained work for administrator review."""
        async with self._operation:
            if self.route is None:
                return []
            return [dict(row) for row in self.store.routes.get(self.route.key, {}).get('queue', [])]

    async def queue_action(self, operation, action):
        """Retry or discard a selected retained item without moving it into a different route."""
        async with self._operation:
            if self.route is None:
                raise ValueError('No configured route')
            row = next((row for row in self.store.routes.get(self.route.key, {}).get('queue', [])
                        if row['operation'] == operation), None)
            if row is None:
                raise ValueError('Unknown queue item')
            if action == 'discard':
                self.store.transition(self.route, operation, 'complete')
            elif (action == 'retry' and row['state'] in ('uncertain', 'failed')
                    and row['direction'] == 'radio' and len(row['text'].encode()) <= 220):
                self.store.transition(self.route, operation, 'queued')
            else:
                raise ValueError('Queue action is unavailable')
            self.journal('queue_reviewed')
            return await self._queue_rows()

    async def _queue_rows(self):
        """Return a snapshot while the caller already owns the route mutation lock."""
        return [dict(row) for row in self.store.routes.get(self.route.key, {}).get('queue', [])]

    async def close(self):
        """Drain owned tasks before closing the native account and radio transports."""
        self.closed = True
        self.public_bridge.stop()
        self.active = False
        if self._restore_task:
            self._restore_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._restore_task
        if self._monitor_task:
            self._monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor_task
        if self._public_task:
            self._public_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._public_task
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._events_task:
            self._events_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._events_task
        with contextlib.suppress(Exception):
            await self.tor.disconnect()
        if self.radio:
            await owned_call(self.radio.close)
        await self.backend.stop()
        await self.updater.stop()
        self.updater.release_assets()
        self.journal('client_stopped')



    def _public_author_blocked(self, author):
        """Apply explicit author and node blocks, including unattributed old radio rows."""
        blocked = self.profile.values.get('blocked', [])
        return author in blocked or (not author and any(isinstance(key, str) and key.startswith('!') for key in blocked))

    def _public_log(self, mode, result, source, channel):
        """Journal mode and channel outcomes without message text or encryption keys."""
        import hashlib
        origin = hashlib.sha256(source.encode()).hexdigest()[:12] if source else '-'
        self.journal('public_' + result, f'Briar/{mode}/source={origin}/channel={channel}')

    async def _run_public(self):
        """Native public collection and radio pacing run independently of private timers."""
        while not self.closed:
            try:
                await self._collect_public()
                await self.public_bridge.tick(private_pending=self._private_radio_ready())
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._public_log('Public', type(error).__name__, '', -1)
            await asyncio.sleep(1)

    async def _public_state(self):
        """Read the existing radio owner state for public route validation."""
        return await owned_call(self.radio.snapshot)

    async def _public_send_radio(self, scope, text, guard):
        """Delegate one authorized public channel frame to the shared radio adapter."""
        return await owned_call(self.radio.send_public, scope, text, guard)

    async def _public_send_chat(self, source, text, operation, guard=lambda: True):
        """Publish attributed radio text only in the currently authorized native forum."""
        if not guard() or not self.public_bridge.active or source != self.public_bridge.settings.source:
            raise ValueError('Public forum route revoked')
        body = radio_text(text)
        if not body.strip():
            return
        try:
            return await self.backend.send_forum(source, body, operation)
        except BackendError as error:
            # An older build may already have committed the wrapped text with this operation.
            # The native receipt rejects changed text without creating a second forum post.
            if body == text or str(error) != 'local_api_http_409':
                raise

    async def _forum_rows(self, source):
        """Read the exact selected native forum through authenticated local IPC."""
        from urllib.parse import quote
        return await self.backend.request('GET', 'bridge/forum/posts?group=' + quote(source, safe=''))

    def _observe_forum_authors(self, rows):
        """Expose recent native forum authors for blocking without saving them as contacts."""
        for row in rows[-200:]:
            author = row.get('authorId')
            if author and not row.get('local'):
                self._public_authors.pop(author, None)
                self._public_authors[author] = row.get('author') or author
        while len(self._public_authors) > 200:
            self._public_authors.pop(next(iter(self._public_authors)))

    async def _collect_public(self):
        """Collect only new remote selected-forum text under the current mode generation."""
        public = self.public_bridge
        if not public.active:
            return
        epoch, source = public.epoch, public.settings.source
        try:
            rows = await self._forum_rows(source)
        except BackendError as error:
            if not public.active or public.epoch != epoch:
                return
            if str(error) == 'local_api_http_404':
                public.stop()
                self._public_log('Public', 'forum_unavailable', source, public.settings.channel)
                return
            raise
        if not public.active or public.epoch != epoch:
            return
        self._observe_forum_authors(rows)
        for row in rows:
            if row['id'] in self._public_baseline:
                continue
            from public_bridge import MARKER, origin_id
            queued = public.chat(row['id'], row['authorId'], row['author'], row['text'],
                source=source, local=row.get('local') is True)
            if (queued or row.get('local') is True or MARKER.match(row['text'])
                    or row['authorId'] in self.profile.values.get('blocked', [])
                    or public.settings.direction not in ('both', 'radio')
                    or origin_id('Briar', source, row['authorId'], row['id']) in public.seen):
                self._public_baseline.add(row['id'])
        if len(self._public_baseline) > 2000:
            self._public_baseline.intersection_update(row['id'] for row in rows)

    async def configure_modes(self, private_enabled, settings, private_args=None, start=False,
                              private_policy=None, ready_routes=None):
        """Persist independent switches and enable validated handlers without reopening the radio."""
        from public_bridge import PublicChannelConsentRequired, PublicSettings
        settings = PublicSettings.read(settings)
        self._mode_epoch += 1
        epoch = self._mode_epoch
        if type(private_enabled) is not bool:
            raise ValueError('Invalid private mode switch')
        previous_policy = self.profile.values.get('bridge_modes', {}).get('private', {})
        private_policy = private_policy if private_policy is not None else previous_policy
        if (not isinstance(private_policy, dict)
                or private_policy.get('direction', 'both') not in ('both', 'briar', 'radio')
                or private_policy.get('mode', 'automatic') not in ('automatic', 'interval', 'once')
                or type(private_policy.get('interval', 60)) is not int
                or not 5 <= private_policy.get('interval', 60) <= 3600):
            raise ValueError('Invalid private bridge policy')
        requested_private, requested_public = private_enabled, asdict(settings)
        if ready_routes is not None:
            ready_private, ready_public = ready_routes
            private_enabled = private_enabled and ready_private
            settings = replace(settings, enabled=settings.enabled and ready_public)
        # Revocation happens before any awaited native read.
        if not private_enabled:
            self.active = False
        if not settings.enabled:
            self.public_bridge.stop()
        self.profile.values['bridge_modes'] = dict(private_enabled=requested_private,
            public=requested_public, private=dict(private_policy))
        self.profile.save()
        if not start and not self._modes_started:
            return
        if start and not private_enabled and not settings.enabled:
            return
        self._modes_started = True
        if private_enabled and (not self.active or start):
            if not private_args:
                raise ValueError('Select and confirm the private endpoints')
            await self.start_bridge(*private_args)
            if epoch != self._mode_epoch:
                self.active = False
                return
        if settings.enabled and self._active_radio_profile:
            from bridge_supervision import validate_profile
            state = await self._public_state()
            if epoch != self._mode_epoch or not self._modes_started:
                return
            validate_profile(state, self._active_radio_profile, public=True)
        settings = self._current_presentation(settings)
        if settings.enabled and (settings != self.public_bridge.settings or not self.public_bridge.active):
            if self.public_bridge.active and replace(self.public_bridge.settings,
                    show_tag=settings.show_tag, show_nickname=settings.show_nickname) == settings:
                self.public_bridge.settings = settings
                await self._persist_resume(self.active or self.public_bridge.active)
                return
            self.public_bridge.stop()
            history = await self._forum_rows(settings.source)
            if epoch != self._mode_epoch or not self._modes_started:
                return
            try:
                await self.public_bridge.configure(asdict(self._current_presentation(settings)), history=history)
            except PublicChannelConsentRequired:
                if self.active:
                    await self._persist_resume(True)
                raise
            self._observe_forum_authors(history)
            if epoch != self._mode_epoch or not self._modes_started:
                return
            self.public_bridge.settings = self._current_presentation(self.public_bridge.settings)
            self._public_baseline = {row['id'] for row in history}
        elif not settings.enabled:
            await self.public_bridge.configure(asdict(settings))
        await self._persist_resume(self.active or self.public_bridge.active)

    def _current_presentation(self, settings):
        """Overlay the last committed preference on a route snapshot taken before an awaited read."""
        stored = self.profile.values.get('bridge_modes', {}).get('public', {})
        if not isinstance(stored, dict):
            return settings
        return replace(settings, show_tag=stored.get('show_tag', settings.show_tag),
                       show_nickname=stored.get('show_nickname', settings.show_nickname))

    async def apply_presentation(self, show_tag, show_nickname):
        """Commit the two switches together before updating either active forwarding leg."""
        if type(show_tag) is not bool or type(show_nickname) is not bool:
            raise ValueError('Invalid forwarded message presentation')
        flags = dict(show_tag=show_tag, show_nickname=show_nickname)
        modes = deepcopy(self.profile.values.get('bridge_modes', {}))
        modes.setdefault('public', {}).update(flags)
        supervision = deepcopy(self.supervisor.value)
        saved_public = supervision.get('resume_route', {}).get('public')
        if saved_public:
            saved_public.update(flags)
        previous = dict(self.profile.values)
        try:
            self.profile.values.update(bridge_modes=modes, autonomy=supervision)
            self.profile.save()
        except Exception:
            self.profile.values.clear()
            self.profile.values.update(previous)
            raise
        self.supervisor.configure(supervision)
        self.public_bridge.settings = replace(self.public_bridge.settings, **flags)

    async def _persist_resume(self, running):
        """Save explicit run intent and immutable node/channel/contact bindings in the profile."""
        from copy import deepcopy
        value = deepcopy(self.supervisor.value)
        value['was_running'] = bool(running)
        if running and self._selection and self.radio:
            epoch = self._mode_epoch
            state = await owned_call(self.radio.snapshot)
            if self.closed or epoch != self._mode_epoch:
                return
            value = deepcopy(self.supervisor.value)
            value['was_running'] = True
            public = self._current_presentation(self.public_bridge.settings)
            private = self.route if self.active else None
            channel = next((row for row in state.get('channels', ()) if row['index'] == public.channel), {})
            proof = dict(selection=deepcopy(self._selection), radio_id=state.get('radio_id'),
                peer=private.peer_id if private else 0, peer_key=private.peer_key if private else '',
                channel=public.channel, channel_fingerprint=channel.get('fingerprint', ''))
            args = [private.author_id, private.peer_id, self.direction, self.mode, self.interval, private.peer_key] if private else None
            value['resume_route'] = dict(network='Briar', profile=proof, private=bool(private),
                public=dict(asdict(public), enabled=self.public_bridge.active), args=args)
        if running and not (self.active or self.public_bridge.active):
            value['was_running'] = False
        self.profile.values['autonomy'] = value
        self.profile.save()
        self.supervisor.configure(value)

    async def _restore_bridge_loop(self):
        """Restore the previously active node only after matching live source and key evidence."""
        from public_bridge import PublicChannelConsentRequired, PublicSettings
        delay = 1
        while self._resume_pending and not self.closed:
            value = self.supervisor.value
            if not value['resume']:
                self._resume_pending = False
                return
            if not self._native_available:
                await asyncio.sleep(5)
                continue
            record = deepcopy(value['resume_route'])
            if record.get('network') != 'Briar' or not isinstance(record.get('profile'), dict):
                self._resume_pending = False
                return
            args = record.get('args')
            if record.get('private') and (not args or not any(row['author']['id'] == args[0] for row in self.contacts)):
                await asyncio.sleep(5)
                continue
            if record.get('private') and args[0] in self.profile.values.get('blocked', []):
                self._resume_pending = False
                self.journal('restore_blocked')
                return
            public = record.get('public', {})
            if public.get('enabled') and not any(row['id'] == public.get('source') for row in self.sources.get('forum', [])):
                await asyncio.sleep(5)
                continue
            try:
                await self.activate_radio_profile(record['profile'], record.get('private', False), public.get('enabled', False), restoring=True)
                if not self._resume_pending or self.closed:
                    return
                public = asdict(self._current_presentation(PublicSettings.read(public)))
                await self.configure_modes(record.get('private', False), public, args, True)
                if not self._resume_pending or self.closed:
                    return
                self._resume_pending = False
                self.journal('bridge_restored')
                return
            except asyncio.CancelledError:
                raise
            except PublicChannelConsentRequired:
                self._resume_pending = False
                self.journal('public_channel_confirmation_required')
                return
            except (ValueError, KeyError, TypeError):
                self._resume_pending = False
                self.journal('restore_blocked')
                return
            except Exception:
                await asyncio.sleep(delay)
                delay = min(300, delay * 2)

    async def configure_supervision(self, value):
        """Persist validated intent and revoke obsolete service probes before another send."""
        from bridge_supervision import settings
        value = settings(value)
        value['was_running'] = self.supervisor.value['was_running']
        value['resume_route'] = self.supervisor.value['resume_route']
        if not value['resume']:
            self._resume_pending = False
        previous = self.profile.values.get('autonomy')
        self.profile.values['autonomy'] = value
        try:
            self.profile.save()
        except Exception:
            self.profile.values['autonomy'] = previous
            raise
        self.supervisor.configure(value)
        self._supervision_changed.set()
        return value

    async def activate_radio_profile(self, profile, private=False, public=False, *, restoring=False):
        """Bind a checked configuration without trusting a reused address or node number."""
        from copy import deepcopy
        from bridge_supervision import validate_profile
        profile = deepcopy(profile)
        if self.active or self.public_bridge.active:
            raise ValueError('Stop the bridge before changing its node')
        if self.closed or (restoring and not self._resume_pending):
            raise ValueError('Radio selection superseded')
        self._mode_epoch += 1
        epoch = self._mode_epoch
        state = await owned_call(self.radio.snapshot)
        if (self.closed or epoch != self._mode_epoch or (restoring and not self._resume_pending)
                or self.active or self.public_bridge.active):
            raise ValueError('Radio selection superseded')
        if self._selection != profile['selection'] or not state.get('connected'):
            state = await self.select_radio(profile['selection'], restoring=restoring, epoch=epoch)
        elif not restoring:
            self._resume_pending = False
            await self._persist_resume(False)
        try:
            validate_profile(state, profile, private, public)
        except Exception:
            await self.clear_radio()
            raise
        self._active_radio_profile = profile
        return state

    async def radio_setup(self, selection, action='refresh', radio_id=0, index=-1, fingerprint='', name=''):
        """Inspect a configured endpoint independently, releasing only its temporary lease."""
        temporary = RadioClient(lambda packet: None)
        try:
            await owned_call(temporary.connect, selection)
            return await owned_call(temporary.setup, action, radio_id, index, fingerprint, name)
        finally:
            await owned_call(temporary.close)

    async def public_channels(self, create=None):
        """Refresh channel choices or create a secondary channel only on explicit request."""
        if create is not None:
            return await owned_call(self.radio.create_channel, create)
        return (await self._public_state()).get('channels', [])

    async def public_sync(self):
        """Collect and arm one public batch without touching the private timer."""
        await self._collect_public()
        self.public_bridge.synchronize_once()
