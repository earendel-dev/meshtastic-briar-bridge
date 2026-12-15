"""Bridge Qt signals to one dedicated asyncio protocol thread with bounded shutdown."""
import asyncio
from collections import deque
import contextlib
from datetime import datetime, timezone
import threading
import re
import json

from journal_export import record

from PySide6.QtCore import QObject, Signal

from bridge_engine import BridgeEngine
from briar_backend import BackendError
import network_probe
import secure_config
from app_preferences import AppPreferences
from desktop_integration import set_login_start
from remote_contacts import RemoteContactError

EVENTS = frozenset('client_started client_stopped engine_cycle_failed radio_input_overflow radio_reconnected radio_reconnect_failed radio_search_started radio_search_finished radio_selected bridge_started bridge_stopped route_blocked forwarded_to_briar radio_message_too_large radio_handoff operation_failed native_events_reconnecting native_client_reconnected native_client_reconnect_failed'.split())
EVENTS = EVENTS | {'radio_ack_overflow', 'radio_acknowledged', 'radio_rejected', 'native_private_rejected'}
EVENTS = EVENTS | {'route_identity_changed'}
EVENTS = EVENTS | {'radio_connection_lost', 'radio_monitor_failed', 'restore_blocked', 'bridge_restored'}
EVENTS = EVENTS | {'queue_reviewed'}
EVENTS = EVENTS | {'forwarding_queue_full'}
EVENTS = EVENTS | {'route_source_unavailable'}
EVENTS = EVENTS | {'admin_radio_' + command + '_' + result
    for command in ('search', 'connect', 'disconnect', 'send', 'clear', 'poll', 'view')
    for result in ('started', 'completed', 'failed')}
EVENTS = EVENTS | {'native_' + code for code in (
    'stream_context_unavailable', 'unexpected_handshake_context', 'return_tag_unrecognised',
    'unexpected_rendezvous_tag', 'return_contact_mismatch', 'unexpected_handshake_tag',
    'listener_closed', 'nearby_no_transport', 'nearby_protocol_started', 'nearby_protocol_finished')}
EVENTS = EVENTS | {'native_sync_' + code for code in (
    'ack_sent', 'batch_sent', 'offer_sent', 'request_sent', 'ack_ready', 'batch_ready',
    'offer_ready', 'request_ready', 'no_offer', 'keepalive', 'stream_ended')}

EVENTS = EVENTS | {'contact_add_started', 'contact_add_rejected', 'contact_add_pending_created', 'contact_removed',
    'bridge_readiness_changed', 'bridge_start_failed', 'contact_recovery_confirmed', 'contact_recovery_cancelled', 'contact_recovery_failed'}


UPDATE_EVENTS = {'updates_checked', 'updates_available', 'updates_check_failed',
                 'updates_verified', 'updates_verification_failed'}
PUBLIC_EVENTS = {'public_' + name for name in (
    'started', 'message_too_large', 'gateway_origin', 'queue_full', 'route_changed',
    'radio_handoff', 'radio_uncertain', 'chat_handoff')}
EVENTS = EVENTS | UPDATE_EVENTS | PUBLIC_EVENTS


class EngineWorker(QObject):
    """Keep GUI objects out of network coroutines and native SDK callbacks."""
    event = Signal(dict)
    completed = Signal(int, object, str)

    def __init__(self, root, profile):
        """Initialize signal endpoints before any asynchronous startup can emit."""
        super().__init__()
        self.root, self.profile = root, profile
        self.loop = None
        self.engine = None
        self.thread = None
        self.lines = deque(maxlen=5000)
        self._journal_sequence = 0
        self._sequence = 0
        self._ready = threading.Event()
        self._closing = False
        self._futures = set()
        self._journal_lock = threading.Lock()
        self._commands = set()
        self._bridge_start_task = None
        self._initializing = None
        self._control = threading.Lock()
        self._shutdown_enqueued = False
        self._wipe_requested = False
        self._settings_lock = None

    def start(self):
        """Start the protocol loop once; report startup through the normal completion channel."""
        self.thread = threading.Thread(target=self._run, name='briar-protocol', daemon=True)
        self.thread.start()

    def _run(self):
        """Own the Windows proactor loop and drain remaining tasks before thread exit."""
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self._initializing = self.loop.create_task(self._initialize())
        with self._control:
            if self._closing and not self._shutdown_enqueued:
                self._shutdown_enqueued = True
                self.loop.create_task(self._shutdown(self._wipe_requested))
        try:
            self.loop.run_forever()
        finally:
            tasks = asyncio.all_tasks(self.loop)
            for task in tasks:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
            self.loop.close()

    async def _initialize(self):
        """Report native readiness without leaking startup exceptions into the interface."""
        try:
            self.engine = BridgeEngine(self.root, self.profile, self.event.emit, self.journal)
            result = await self.engine.start()
            self.event.emit(dict(kind='ready', **result))
        except Exception as error:
            self.journal('operation_failed', type(error).__name__)
            self.event.emit(dict(kind='startup_failed'))

    def journal(self, code, detail=None):
        """Retain only enumerated event codes, never raw paths, contacts or protocol content."""
        if code not in EVENTS and re.fullmatch(r'native_exception_[A-Za-z0-9_]{1,80}', code) is None:
            code = 'operation_failed'
        timestamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        line = timestamp + ' ' + code
        diagnostic = {}
        event_type = 'native_exception' if code.startswith('native_exception_') else code
        if code == 'bridge_readiness_changed':
            from bridge_diagnostics import safe_context
            context = safe_context(detail)
            line += ' ' + json.dumps(context,sort_keys=True,separators=(',',':'))
            diagnostic = {key: context[key] for key in ('private_on', 'public_on', 'channel', 'missing')
                          if key in context}
        elif code == 'contact_add_rejected' and detail in ('remote_invalid_link','remote_invalid_alias',
                'remote_own_link','remote_already_contact','remote_already_pending','remote_request_failed'):
            line += ' ' + detail
        # Other dynamic details, including arbitrary exception text, stay excluded.
        warning = any(word in code for word in ('failed', 'overflow', 'rejected', 'blocked',
                                                  'lost', 'too_large', 'queue_full', 'unavailable', 'uncertain', 'route_changed'))
        level = 'ERROR' if code.startswith('native_exception_') else 'WARNING' if warning else 'INFO'
        entry = record(timestamp, event_type, level, **diagnostic)
        with self._journal_lock:
            self.lines.append((entry, line))
            self._journal_sequence += 1
        self.event.emit(dict(kind='journal', line=line, code=code))

    def export_log(self):
        """Snapshot the bounded anonymous journal for an explicit user export."""
        with self._journal_lock:
            return '\n'.join(line for _, line in self.lines) + '\n'

    def journal_snapshot(self):
        """Return one bounded snapshot with the number of overwritten events."""
        with self._journal_lock:
            return self._journal_sequence, tuple(self.lines), self._journal_sequence - len(self.lines)

    def submit(self, command, *args):
        """Schedule an allowlisted command and marshal completion back to Qt."""
        if self._closing or not self._ready.is_set() or len(self._futures) >= 64:
            return None
        self._sequence += 1
        token = self._sequence
        future = asyncio.run_coroutine_threadsafe(self._execute(command, args), self.loop)
        self._futures.add(future)

        def finished(result):
            """Emit a fixed error code instead of a raw native or protocol exception."""
            self._futures.discard(result)
            try:
                self.completed.emit(token, result.result(), '')
            except Exception as error:
                if command in ('start_bridge','configure_modes'):
                    from bridge_diagnostics import startup_failure
                    self.journal('bridge_start_failed')
                    self.completed.emit(token, None, startup_failure(error))
                else:
                    self.journal('operation_failed')
                    reason = ('tor_not_connected' if command == 'reachability'
                              and isinstance(error, ValueError) and error.args == ('Tor unavailable',)
                              else 'operation_failed')
                    self.completed.emit(token, None, reason)

        future.add_done_callback(finished)
        return token

    async def _execute(self, command, args):
        """Retain native command tasks until their cancellation cleanup has completed."""
        task = asyncio.current_task()
        self._commands.add(task)
        starting = command == 'start_bridge' or (command == 'configure_modes' and len(args) > 3 and args[3] is True)
        try:
            if starting:
                if self._bridge_start_task is not None:
                    raise ValueError('Bridge startup is already pending')
                self._bridge_start_task = task
            elif command == 'stop_bridge' and self._bridge_start_task is not None:
                startup, self._bridge_start_task = self._bridge_start_task, None
                startup.cancel()
            result = await self._dispatch(command, args)
            return self._bridge_activity() if starting or command == 'stop_bridge' else result
        except asyncio.CancelledError:
            if starting and self._bridge_start_task is not task:
                return self._bridge_activity()
            raise
        finally:
            if self._bridge_start_task is task:
                self._bridge_start_task = None
            self._commands.discard(task)

    def _bridge_activity(self):
        """Return the committed route state with Start/Stop completion."""
        engine = self.engine
        return dict(active=engine.active or engine.public_bridge.active, private_active=engine.active,
                    public_active=engine.public_bridge.active, resume_pending=engine._resume_pending)

    async def _save_ui_choice(self, name, value):
        """Serialize local UI writes with Apply so a failed native Apply cannot revert them."""
        if self._settings_lock is None:
            self._settings_lock = asyncio.Lock()
        async with self._settings_lock:
            previous = self.profile.values.get(name, 'dark' if name == 'ui_theme' else 'en')
            self.profile.values[name] = value
            try:
                self.profile.save()
            except Exception:
                self.profile.values[name] = previous
                raise
            return value

    async def _dispatch(self, command, args):
        """Resolve explicit operations; never expose arbitrary object attribute invocation."""
        if command == 'theme':
            theme, = args
            if not isinstance(theme, str) or theme not in ('dark', 'light', 'bitchat'):
                raise ValueError('Unsupported theme')
            return await self._save_ui_choice('ui_theme', theme)
        if command == 'language':
            language, = args
            if language not in ('en', 'ru', 'zh', 'fa'):
                raise ValueError('Unsupported interface language')
            await self._save_ui_choice('language', language)
            return True
        if command == 'bridge_diagnostics':
            self.journal('bridge_readiness_changed', args[0])
            return True
        if command == 'contact_recovery_notice':
            if args[0] in ('contact_recovery_confirmed','contact_recovery_cancelled','contact_recovery_failed'):
                self.journal(args[0])
            return True
        engine = self.engine
        if command == 'add_remote_contact':
            self.journal('contact_add_started')
            try:
                await engine.backend.add_remote_contact(*args)
                self.journal('contact_add_pending_created')
                return dict(added=True)
            except RemoteContactError as error:
                self.journal('contact_add_rejected', error.code)
                result = dict(added=False, error=error.code)
                if error.author_id:
                    result['author_id'] = error.author_id
                return result
        commands = dict(delete_contact=engine.delete_contact, delete_older_contacts=engine.delete_older_contacts,
                        search=engine.search, select_radio=engine.select_radio,
                        clear_radio=engine.clear_radio,
                        start_bridge=engine.start_bridge, stop_bridge=engine.stop_bridge,
                        sync_once=engine.synchronize_once, request=engine.backend.request,
                        queue_snapshot=engine.queue_snapshot, queue_action=engine.queue_action,
                        public_queue_review=engine.public_bridge.review,
                        public_queue_action=engine.public_bridge.queue_action,
                        send_private=engine.backend.send_private, tor_connect=engine.tor.connect,
                        read_private=engine.backend.read_private,
                        tor_disconnect=engine.tor.disconnect, new_circuit=engine.tor.new_circuit,
                        check_updates=engine.updater.check)
        if command == 'reachability':
            proxy = f'127.0.0.1:{engine.backend.socks_port}' if args[0] else None
            if proxy and engine.tor.state['status'] != 'connected':
                raise ValueError('Tor unavailable')
            return await network_probe.reachability(proxy)
        if command in ('configure_modes', 'apply_presentation'):
            if self._settings_lock is None:
                self._settings_lock = asyncio.Lock()
            async with self._settings_lock:
                if command == 'apply_presentation':
                    return await engine.apply_presentation(*args)
                return await engine.configure_modes(*args)
        if command == 'activate_profile':
            return await engine.activate_radio_profile(*args)
        if command == 'radio_setup':
            return await engine.radio_setup(*args)
        if command == 'supervision':
            if self._settings_lock is None:
                self._settings_lock = asyncio.Lock()
            async with self._settings_lock:
                return await engine.configure_supervision(*args)
        if command == 'public_channels':
            return await engine.public_channels(*args)
        if command == 'public_sync':
            return await engine.public_sync()
        if command == 'apply':
            if self._settings_lock is None:
                self._settings_lock = asyncio.Lock()
            async with self._settings_lock:
                return await self._apply(args[0])
        if command == 'block':
            author, blocked = args
            if not isinstance(author, str) or not author or type(blocked) is not bool:
                raise ValueError('Invalid forwarding block')
            engine.public_bridge.retire_blocked()
            current = set(self.profile.values.get('blocked', []))
            current.add(author) if blocked else current.discard(author)
            if blocked and engine.route is not None and engine.route.author_id == author:
                engine.active = False
            previous = self.profile.values.get('blocked', [])
            self.profile.values['blocked'] = sorted(current)
            try:
                self.profile.save()
            except Exception:
                self.profile.values['blocked'] = previous
                raise
            engine.public_bridge.retire_blocked()
            return True
        if command == 'password':
            password, current = args
            secure_config.change_password(self.profile.path, password, current_password=current)
            return True
        if command == 'check_updates':
            if engine.tor.state['status'] != 'connected':
                raise ValueError('Tor unavailable')
            return await engine.updater.check(f'127.0.0.1:{engine.backend.socks_port}')
        if command not in commands:
            raise ValueError('Unsupported command')
        return await commands[command](*args)

    async def _apply(self, values):
        """Validate and apply native permissions before committing the settings document."""
        transport = values.get('tor_transport')
        bridges = values.get('tor_bridges')
        if transport not in ('auto', 'direct', 'obfs4', 'snowflake', 'webtunnel'):
            raise ValueError('Invalid Tor transport')
        if not isinstance(bridges, list) or len(bridges) > 8:
            raise ValueError('Invalid bridge list')
        for line in bridges:
            if not isinstance(line, str) or len(line.encode()) > 2048 or any(ord(c) < 32 for c in line):
                raise ValueError('Invalid bridge line')
            if not line.startswith(('obfs4 ', 'snowflake ', 'webtunnel ')):
                raise ValueError('Unsupported bridge transport')
        for name in ('lan', 'bluetooth', 'internet', 'tor_auto_update'):
            if type(values.get(name)) is not bool:
                raise ValueError('Invalid native permission')
        preferences = values.get('preferences')
        if not isinstance(preferences, dict) or set(preferences) != set(AppPreferences.__dataclass_fields__) or any(type(v) is not bool for v in preferences.values()):
            raise ValueError('Invalid desktop preferences')
        engine = self.engine
        channels = ('lan', 'bluetooth', 'internet')
        names = (*channels, 'tor_transport', 'tor_bridges', 'tor_auto_update', 'preferences')
        async with engine._operation:
            old = {name: self.profile.values[name] for name in names if name in self.profile.values}
            old_channels = {name: old.get(name, True) for name in channels}
            new_channels = {name: values[name] for name in channels}
            native_changed = old_channels != new_channels or engine.tor.allowed != values['internet']
            old_login = old.get('preferences', {}).get('start_at_login', False)
            login_changed = False
            try:
                if not values['internet'] and engine.tor.allowed:
                    # The native policy request also stops Tor if the controller RPC fails.
                    with contextlib.suppress(BackendError):
                        await engine.tor.set_allowed(False)
                if native_changed:
                    await engine.backend.request('POST', 'bridge/transports', new_channels)
                if preferences['start_at_login'] != old_login:
                    await asyncio.to_thread(set_login_start, preferences['start_at_login'], self.profile.directory)
                    login_changed = True
                self.profile.values.update({name: values[name] for name in names})
                self.profile.save()
            except (Exception, asyncio.CancelledError):
                for name in names:
                    if name in old:
                        self.profile.values[name] = old[name]
                    else:
                        self.profile.values.pop(name, None)
                try:
                    if native_changed:
                        try:
                            await engine.backend.request('POST', 'bridge/transports', old_channels)
                        except BackendError:
                            # A partially applied policy may have granted a native transport.
                            try:
                                with contextlib.suppress(BackendError):
                                    await engine.tor.set_allowed(False)
                            finally:
                                await engine.backend.stop()
                        if engine.tor.allowed != old_channels['internet']:
                            await engine.tor.set_allowed(old_channels['internet'])
                finally:
                    if login_changed:
                        await asyncio.to_thread(set_login_start, old_login, self.profile.directory)
                raise
            if values['internet'] and not engine.tor.allowed:
                await engine.tor.set_allowed(True)
        return values

    def shutdown(self, wipe=False):
        """Stop accepting work and perform terminal cleanup before reporting completion."""
        with self._control:
            if self._closing:
                return
            self._closing = True
            self._wipe_requested = bool(wipe)
            if self.loop is not None and self._ready.is_set():
                self._shutdown_enqueued = True
                asyncio.run_coroutine_threadsafe(self._shutdown(wipe), self.loop)

    async def _shutdown(self, wipe):
        """Cancel submitted work, stop native owners, then optionally remove the private tree."""
        try:
            if self._initializing and not self._initializing.done():
                self._initializing.cancel()
                await asyncio.gather(self._initializing, return_exceptions=True)
            for task in tuple(self._commands):
                task.cancel()
            await asyncio.gather(*tuple(self._commands), return_exceptions=True)
            if self.engine is not None:
                await self.engine.close()
            if wipe:
                await asyncio.to_thread(set_login_start, False, self.profile.directory)
                await asyncio.to_thread(self.profile.wipe)
            else:
                self.profile.close()
            self.event.emit(dict(kind='closed', wiped=wipe))
        except Exception:
            self.event.emit(dict(kind='close_failed'))
            with self._control:
                self._closing = False
                self._shutdown_enqueued = False
        else:
            self.loop.call_soon(self.loop.stop)
