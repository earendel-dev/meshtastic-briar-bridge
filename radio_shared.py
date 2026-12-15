"""Current-user authenticated Windows IPC for one physical Meshtastic owner.

Only the SDK owner holds a COM/BLE/TCP handle. Both applications use the same
versioned pipe protocol and one bounded priority scheduler, including chat sends.
"""
from __future__ import annotations

from collections import deque, OrderedDict
import base64
import contextlib
import errno
import hashlib
import itertools
import json
import os
from pathlib import Path
import queue
import secrets
import threading
import time
from types import SimpleNamespace

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message
from pubsub import pub

MAX_FRAME = 8 * 1024 * 1024
MAX_CONNECTIONS = 32
AUTH_TIMEOUT = 3
CALLBACK_TTL = 600
MAX_CALLBACKS = 512
_owners = {}
_registry = threading.RLock()


def _credential(data, protect):
    """Use the same DPAPI context in both products, independent of profile formats."""
    import ctypes
    from ctypes import wintypes
    from secure_config import _Blob
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    operation = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = _Blob()
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise OSError('Shared radio credential could not be authenticated')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(output.data, 0, output.size)
        kernel.LocalFree(output.data)


def _types():
    """Resolve only the SDK protobuf types carried through this IPC protocol."""
    from meshtastic.protobuf import channel_pb2, mesh_pb2
    return dict(Channel=channel_pb2.Channel, MeshPacket=mesh_pb2.MeshPacket,
                MyNodeInfo=mesh_pb2.MyNodeInfo, DeviceMetadata=mesh_pb2.DeviceMetadata)


def _encode(value):
    """Convert supported SDK objects to inert JSON data."""
    if isinstance(value, bytes):
        return {'@bytes': base64.b64encode(value).decode('ascii')}
    if isinstance(value, SimpleNamespace):
        return {'@fields': vars(value)}
    name = type(value).__name__
    if type(value) is _types().get(name):
        return {'@protobuf': name, 'data': base64.b64encode(value.SerializeToString()).decode('ascii')}
    raise TypeError('Unsupported radio IPC value')


def _decode(value):
    """Restore explicitly supported data types without loading code or arbitrary classes."""
    if set(value) == {'@bytes'}:
        return base64.b64decode(value['@bytes'], validate=True)
    if set(value) == {'@fields'} and isinstance(value['@fields'], dict):
        return SimpleNamespace(**value['@fields'])
    if set(value) == {'@protobuf', 'data'}:
        cls = _types().get(value['@protobuf'])
        if cls is None:
            raise ValueError('Unsupported radio IPC protobuf')
        return cls.FromString(base64.b64decode(value['data'], validate=True))
    return value


def _send(connection, value):
    """Send one bounded JSON frame."""
    blob = json.dumps(value, default=_encode, separators=(',', ':')).encode('utf-8')
    if len(blob) > MAX_FRAME:
        raise ValueError('Radio IPC response is too large')
    connection.send_bytes(blob)


def _recv(connection):
    """Decode an authenticated frame using the message schema's allowed data types."""
    from google.protobuf.message import DecodeError
    try:
        return json.loads(connection.recv_bytes(MAX_FRAME), object_hook=_decode)
    except (DecodeError, UnicodeError, TypeError, RecursionError) as error:
        raise ValueError("Invalid radio IPC frame") from error


class _AuthConnection:
    """Apply one finite deadline to the standard multiprocessing HMAC exchange."""

    def __init__(self, connection):
        """Start the authentication deadline for one connection."""
        self.connection = connection
        self.deadline = time.monotonic() + AUTH_TIMEOUT

    def send_bytes(self, data):
        """Send a short handshake frame through the native connection."""
        self.connection.send_bytes(data)

    def recv_bytes(self, limit):
        """Reject silent clients before waiting for a handshake frame."""
        if not self.connection.poll(max(0, self.deadline - time.monotonic())):
            raise TimeoutError('Radio IPC authentication expired')
        return self.connection.recv_bytes(limit)


def _open_authenticated_client(address, auth):
    """Use the same bounded mutual authentication on both ends of a radio pipe."""
    from multiprocessing.connection import Client, answer_challenge, deliver_challenge
    connection = Client(address, family='AF_PIPE')
    try:
        bounded = _AuthConnection(connection)
        answer_challenge(bounded, auth)
        deliver_challenge(bounded, auth)
        return connection
    except BaseException:
        connection.close()
        raise


class _Connected:
    def __init__(self, proxy):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        self.proxy = proxy

    def is_set(self):
        """Read the actual shared-owner connection state."""
        return not self.proxy._wantExit and self.proxy._request('connected')


class RadioProxy:
    """The deliberately small SDK surface used by both bridge applications."""

    def __init__(self, address, auth):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        from multiprocessing import AuthenticationError
        self._connection = _open_authenticated_client(address, auth)
        self._events = None
        self._mutex = threading.RLock()
        self._wantExit = False
        self._closing = False
        self._address, self._auth = address, auth
        self._callbacks = OrderedDict()
        self._callback_lock = threading.Lock()
        self._counter = itertools.count()
        try:
            self._events = _open_authenticated_client(address, auth)
            self._lease = self._request('lease')
            _send(self._events, ('events', (self._lease,), {}))
        except (AuthenticationError, OSError, EOFError, ValueError) as error:
            self._connection.close()
            if self._events is not None:
                self._events.close()
            raise RuntimeError('Shared radio owner did not accept the current IPC protocol') from error
        self.isConnected = _Connected(self)
        self._meshbridge_shared = True
        self._reader = threading.Thread(target=self._read_events, daemon=True, name='shared-radio-events')
        self._reader.start()

    def _request(self, command, *args, **kwargs):
        """Serialize one RPC and reject missing or failed responses."""
        with self._mutex:
            if self._wantExit:
                raise ConnectionError('Shared radio closed')
            _send(self._connection, (command, args, kwargs))
            if not self._connection.poll(60):
                self._wantExit = True
                raise TimeoutError('Shared radio operation timed out')
            okay, value = _recv(self._connection)
            if not okay:
                raise ConnectionError('Shared radio operation failed: ' + value)
            return value

    @property
    def myInfo(self):
        """Return the physical owner identity from the SDK cache."""
        return self._request('get', 'myInfo')

    @property
    def nodesByNum(self):
        """Read the shared SDK node cache without another physical connection."""
        return {int(number): node for number, node in self._request('get', 'nodesByNum').items()}

    @property
    def nodes(self):
        """Return the shared SDK string-keyed node cache."""
        return self._request('get', 'nodes')

    @property
    def metadata(self):
        """Retain firmware-version prerequisites for private PKI routing across IPC."""
        return self._request('get', 'metadata')

    def getMyNodeInfo(self):
        """Resolve the connected radio itself from its MyInfo node number."""
        return self.nodesByNum.get(self.myInfo.my_node_num, {})

    @property
    def localNode(self):
        """Return channel-cache snapshots and the local node identity."""
        return SimpleNamespace(channels=self._request('channels'), nodeNum=self.myInfo.my_node_num)

    def sendHeartbeat(self):
        """Delegate local PhoneAPI liveness to the physical connection owner."""
        return self._request('heartbeat')

    def configure_secondary(self, *args):
        """Serialize a confirmed single-slot mutation through the physical radio owner."""
        return self._request('configure_secondary', *args)

    def create_secondary(self, name):
        """Request one explicit secondary-channel creation through the physical owner."""
        return self._request('create_secondary', name)

    def sendData(self, *args, **kwargs):
        """Submit an SDK data packet through the shared priority scheduler."""
        return self._send_packet('sendData', args, kwargs)

    def sendText(self, *args, **kwargs):
        """Submit an SDK text packet through the shared priority scheduler."""
        return self._send_packet('sendText', args, kwargs)

    def _remember_callback(self, key, callback):
        """Cap pending ACK handlers on an otherwise quiet connection."""
        with self._callback_lock:
            self._callbacks[key] = (time.monotonic(), callback)
            if len(self._callbacks) > MAX_CALLBACKS:
                self._callbacks.popitem(last=False)

    def _take_callback(self, key):
        """Consume a completed or failed operation's callback at most once."""
        with self._callback_lock:
            return self._callbacks.pop(key, None)

    def _expire_callbacks(self):
        """Release expired callbacks even when the radio emits no events."""
        cutoff = time.monotonic() - CALLBACK_TTL
        with self._callback_lock:
            while self._callbacks and next(iter(self._callbacks.values()))[0] < cutoff:
                self._callbacks.popitem(last=False)

    def send_guarded(self, method, args, kwargs, guard, scope=None, private_scope=None, *, relay_frame=False):
        """Revoke work waiting inside the shared scheduler when its mode is switched off."""
        if not guard():
            raise ValueError('Radio route revoked')
        key = str(next(self._counter))
        callback = kwargs.pop('onResponse', None)
        if callback:
            self._remember_callback(key, callback)
        finished = threading.Event()
        def watch():
            """Cancel an unsent scheduler job when its forwarding route is revoked."""
            from multiprocessing.connection import Client
            while not finished.wait(.05):
                if not guard():
                    with contextlib.suppress(OSError, EOFError):
                        with Client(self._address, family='AF_PIPE', authkey=self._auth) as control:
                            _send(control, ('cancel', (self._lease, key), {}))
                            _recv(control)
                    return
        watcher = threading.Thread(target=watch, daemon=True, name='radio-route-guard')
        watcher.start()
        try:
            return self._request('send', self._lease, key, method, args,
                dict(kwargs, _public_scope=scope, _private_scope=private_scope, _relay_frame=relay_frame))
        except BaseException:
            self._take_callback(key)
            raise
        finally:
            finished.set()
            watcher.join(1)

    def _send_packet(self, method, args, kwargs):
        """Retain an optional ACK callback under this connection lease."""
        callback = kwargs.pop('onResponse', None)
        key = str(next(self._counter))
        if callback:
            self._remember_callback(key, callback)
        try:
            result = self._request('send', self._lease, key, method, args, kwargs)
            return result
        except BaseException:
            self._take_callback(key)
            raise

    def _read_events(self):
        """Dispatch bounded incoming packets and ACKs under this exact proxy identity."""
        try:
            while not self._wantExit:
                self._expire_callbacks()
                if not self._events.poll(1):
                    continue
                kind, value = _recv(self._events)
                if kind == 'packet':
                    pub.sendMessage('meshtastic.receive', packet=value, interface=self)
                elif kind == 'callback':
                    key, packet = value
                    entry = self._take_callback(key)
                    if entry:
                        entry[1](packet)
                elif kind == 'lost':
                    raise ConnectionError('Shared radio event queue overflow')
        except (OSError, EOFError, ValueError, TypeError):
            if not self._wantExit and not self._closing:
                self._wantExit = True
                pub.sendMessage('meshtastic.connection.lost', interface=self)

    def close(self):
        """Release this client lease without closing another participant connection."""
        with self._mutex:
            self._closing = True
            if not self._wantExit:
                with contextlib.suppress(Exception):
                    self._request('release', self._lease)
            self._wantExit = True
            self._connection.close()
            self._events.close()
        with self._callback_lock:
            self._callbacks.clear()

    def invalidate(self):
        """Retire a failed physical owner so every application can recover on a fresh SDK."""
        if not self._wantExit:
            with contextlib.suppress(Exception):
                self._request('retire', self._lease)
        self.close()


def _sdk_fields(value):
    """Copy decoded SDK data and represent nested protobufs as plain fields."""
    if isinstance(value, dict):
        return {key: _sdk_fields(item) for key, item in value.items() if key != 'raw'}
    if isinstance(value, (list, tuple)):
        return [_sdk_fields(item) for item in value]
    if isinstance(value, Message):
        return MessageToDict(value)
    return value


class RadioOwner:
    """An endpoint's SDK, bounded event queues and one private-first TX worker."""

    def __init__(self, interface, listener, auth, endpoint_guard=None):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        self.interface, self.listener, self.auth = interface, listener, auth
        self.lock = threading.RLock()
        self.event_lock = threading.RLock()
        self.leases = {}
        self.stopped = False
        self.jobs = queue.PriorityQueue(maxsize=200)
        self.counter = itertools.count()
        self.last_public = 0.0
        self.seen = OrderedDict()
        self.cancelled = OrderedDict()
        self.sdk_callbacks = OrderedDict()
        self.connections = set()
        self.connection_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.metadata_path = None
        self.endpoint_guard = endpoint_guard
        self._packet_callback = self._packet
        pub.subscribe(self._packet_callback, 'meshtastic.receive')
        self.listener_thread = threading.Thread(target=self._accept, daemon=True, name='shared-radio-listener')
        self.listener_thread.start()
        threading.Thread(target=self._transmit, daemon=True, name='shared-radio-tx').start()

    def _packet(self, packet, interface=None):
        """Fan out SDK packets without acquiring the radio mutation mutex."""
        if interface is self.interface:
            packet = _sdk_fields(packet)
            if packet.get('to') == 0xffffffff:
                from public_bridge import channel_rows
                channel = packet.get('channel', 0)
                entry = next((row for row in channel_rows(interface) if row['index'] == channel), None)
                local = getattr(getattr(interface, 'myInfo', None), 'my_node_num', None)
                packet['_radio_scope'] = (local, channel, entry['fingerprint']) if entry and local else ()
            for lease in list(self.leases):
                self._event(lease, ('packet', packet))

    def _event(self, lease, event):
        """Retain bounded callback traffic under a separate short-held event lock."""
        with self.event_lock:
            events = self.leases.get(lease)
            if events is not None:
                if len(events) >= 1000:
                    events.clear()
                    events.append(('lost', None))
                else:
                    events.append(event)

    def _accept(self):
        """Keep accepting new clients independently of each bounded authentication."""
        while not self.stopped:
            try:
                connection = self.listener.accept()
            except (OSError, EOFError):
                return
            if self.stopped or not self.connection_slots.acquire(blocking=False):
                connection.close()
                continue
            self.connections.add(connection)
            threading.Thread(target=self._authenticate, args=(connection,), daemon=True).start()

    def _authenticate(self, connection):
        """Authenticate before decoding any application frames."""
        from multiprocessing import AuthenticationError
        from multiprocessing.connection import answer_challenge, deliver_challenge
        try:
            bounded = _AuthConnection(connection)
            deliver_challenge(bounded, self.auth)
            answer_challenge(bounded, self.auth)
            self._serve(connection)
        except (AuthenticationError, OSError, EOFError, ValueError, TypeError, RecursionError):
            pass
        finally:
            connection.close()
            self.connections.discard(connection)
            self.connection_slots.release()

    def _serve(self, connection):
        """Execute only the allowlisted radio IPC operations for one client lease."""
        owned_lease = None
        try:
            while not self.stopped:
                command, args, kwargs = _recv(connection)
                try:
                    if command == 'events':
                        lease = args[0]
                        while not self.stopped:
                            with self.event_lock:
                                events = self.leases.get(lease)
                                if events is None:
                                    return
                                event = events.popleft() if events else None
                            if event:
                                try:
                                    _send(connection, event)
                                except (TypeError, ValueError):
                                    _send(connection, ('lost', None))
                                    return
                            else:
                                time.sleep(.05)
                        return
                    if command == 'lease':
                        with self.lock:
                            if owned_lease is not None or self.stopped:
                                raise ValueError('Invalid radio lease')
                            owned_lease = secrets.token_hex(16)
                            self.leases[owned_lease] = deque()
                        value = owned_lease
                    elif command == 'release':
                        if owned_lease is None or args[0] != owned_lease:
                            raise ValueError('Invalid radio lease')
                        self._release_lease(owned_lease, connection)
                        owned_lease = None
                        _send(connection, (True, None))
                        return
                    elif command == 'retire':
                        if owned_lease is None or args[0] != owned_lease:
                            raise ValueError('Invalid radio lease')
                        _send(connection, (True, None))
                        self._retire()
                        return
                    elif command == 'get' and args[0] in ('myInfo', 'nodesByNum', 'nodes', 'metadata'):
                        with self.lock:
                            value = getattr(self.interface, args[0])
                            if args[0] in ('nodesByNum', 'nodes'):
                                value = _sdk_fields(value or {})
                    elif command == 'channels':
                        with self.lock:
                            value = list(self.interface.localNode.channels or ())
                    elif command == 'connected':
                        from connection_health import heartbeat_reply_supported
                        last = getattr(self.interface, '_last_radio_rx', None)
                        stale = (isinstance(last, (int, float)) and heartbeat_reply_supported(self.interface)
                            and time.monotonic() - last >= 90)
                        value = not self.interface._wantExit and self.interface.isConnected.is_set() and not stale
                    elif command == 'heartbeat':
                        with self.lock:
                            value = self.interface.sendHeartbeat()
                    elif command == 'cancel':
                        with self.lock:
                            self.cancelled[tuple(args)] = None
                            while len(self.cancelled) > 4096:
                                self.cancelled.popitem(last=False)
                        value = None
                    elif command == 'configure_secondary':
                        from bridge_supervision import secondary_action
                        with self.lock:
                            value = secondary_action(self.interface, *args)
                    elif command == 'create_secondary':
                        from public_bridge import create_secondary
                        with self.lock:
                            value = create_secondary(self.interface, args[0])
                    elif command == 'send':
                        lease, key, method, positional, options = args
                        if owned_lease is None or lease != owned_lease or method not in ('sendText', 'sendData'):
                            raise ValueError('Invalid radio send')
                        private = options.get('destinationId') not in (None, 0xffffffff, '^all', '!ffffffff')
                        completed, result = threading.Event(), []
                        self.jobs.put_nowait((0 if private else 1, next(self.counter),
                            (lease, key, method, positional, options, completed, result)))
                        if not completed.wait(55):
                            completed.set()  # A timed-out queued job must never start later.
                            raise TimeoutError('Radio transmission queue busy')
                        okay, value = result[0]
                        if not okay:
                            raise ConnectionError(value)
                    else:
                        raise ValueError('Unsupported radio IPC operation')
                    _send(connection, (True, value))
                except Exception as error:
                    _send(connection, (False, type(error).__name__))
        except (OSError, EOFError):
            pass
        finally:
            connection.close()
            self.connections.discard(connection)
            if owned_lease:
                self._release_lease(owned_lease)

    def _release_lease(self, lease, reply=None):
        """Acknowledge a final explicit release after the SDK transport has closed."""
        with self.lock:
            self.leases.pop(lease, None)
            if not self.leases and not self.stopped:
                self._retire(reply)

    def _retire(self, reply=None):
        """Close a failed or unleased owner exactly once and wake all connected proxies."""
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            try:
                pub.unsubscribe(self._packet_callback, 'meshtastic.receive')
                self.listener.close()
                self.listener_thread.join(1)
                for connection in list(self.connections):
                    if connection is not reply:
                        with contextlib.suppress(OSError):
                            connection.close()
            finally:
                try:
                    self.interface.close()
                finally:
                    if self.metadata_path:
                        with contextlib.suppress(OSError):
                            self.metadata_path.unlink(missing_ok=True)
                    if self.endpoint_guard is not None:
                        self.endpoint_guard.close()

    def _expire_sdk_callbacks(self):
        """Retire timed-out response handlers still held by the physical Meshtastic SDK."""
        table = getattr(self.interface, 'responseHandlers', None)
        cutoff = time.monotonic() - CALLBACK_TTL
        while self.sdk_callbacks:
            packet_id, (created, callback) = next(iter(self.sdk_callbacks.items()))
            if created >= cutoff and len(self.sdk_callbacks) <= MAX_CALLBACKS:
                break
            self.sdk_callbacks.popitem(last=False)
            if table is not None and getattr(table.get(packet_id), 'callback', None) is callback:
                table.pop(packet_id, None)

    def _transmit(self):
        """Send sequentially, prioritizing private packets and pacing public traffic."""
        while not self.stopped:
            self._expire_sdk_callbacks()
            try:
                priority, order, job = self.jobs.get(timeout=.2)
            except queue.Empty:
                continue
            lease, key, method, args, kwargs, completed, result = job
            if completed.is_set():
                continue
            if self.stopped or lease not in self.leases or (lease, key) in self.cancelled:
                result.append((False, 'RadioRouteRevoked'))
                completed.set()
                continue
            if priority and time.monotonic() - self.last_public < 15:
                # Put public work back so a newly arriving private packet takes precedence.
                try:
                    self.jobs.put_nowait((priority, order, job))
                except queue.Full:
                    result.append((False, 'RadioQueueFull'))
                    completed.set()
                time.sleep(.05)
                continue
            try:
                if lease not in self.leases:
                    raise ConnectionError('Radio lease closed')
                callback = lambda packet, owner=lease, token=key: self._event(owner, ('callback', (token, _sdk_fields(packet))))
                # callbacks only have protocol meaning for acknowledged packets.
                if kwargs.get('wantAck'):
                    kwargs['onResponse'] = callback
                with self.lock:
                    if self.stopped or lease not in self.leases or (lease, key) in self.cancelled or completed.is_set():
                        raise ValueError('Radio route revoked')
                    scope = kwargs.pop('_public_scope', None)
                    private_scope = kwargs.pop('_private_scope', None)
                    relay_frame = kwargs.pop('_relay_frame', False)
                    if scope:
                        from public_bridge import BROADCAST, channel_rows
                        channel = next((row for row in channel_rows(self.interface) if row['index'] == scope[2]), None)
                        if self.interface.myInfo.my_node_num != scope[1] or not channel or channel['fingerprint'] != scope[3]:
                            raise ValueError('Public channel identity changed')
                        if (private_scope or method != 'sendData' or kwargs.get('destinationId') != BROADCAST
                                or kwargs.get('portNum') != 1 or kwargs.get('channelIndex') != scope[2]
                                or kwargs.get('pkiEncrypted')):
                            raise ValueError('Public transmission does not match its channel scope')
                    if private_scope:
                        local, peer, expected = private_scope
                        actual = self.interface.nodesByNum.get(peer, {}).get('user', {}).get('publicKey')
                        actual = base64.b64decode(actual, validate=True) if isinstance(actual, str) else actual
                        if (self.interface.myInfo.my_node_num != local or actual != expected
                                or kwargs.get('destinationId') != peer or kwargs.get('pkiEncrypted') is not True
                                or kwargs.get('publicKey') != expected):
                            raise ValueError('Private radio identity changed')
                    identity = None
                    if relay_frame:
                        from public_bridge import MARKER, public_radio_payload
                        if (not scope or scope[0] == 'administrator'
                                or not args or not isinstance(args[0], bytes) or len(args[0]) > 220):
                            raise ValueError('An authorized public bridge frame is required')
                        text = args[0].decode('utf-8')
                        marker = MARKER.match(text)
                        if marker is None:
                            raise ValueError('Invalid public bridge frame')
                        identity = (scope[1], scope[2], scope[3], marker[1], marker[2])
                        if identity in self.seen:
                            result.append((True, self.seen[identity]))
                            continue
                        # Only the SDK gets the display payload; local listeners still get the origin.
                        args = (public_radio_payload(text), *args[1:])
                    value = getattr(self.interface, method)(*args, **kwargs)
                    packet_id = getattr(value, 'id', None)
                    if packet_id is not None and kwargs.get('wantAck'):
                        self.sdk_callbacks.pop(packet_id, None)
                        self.sdk_callbacks[packet_id] = (time.monotonic(), callback)
                if priority:
                    self.last_public = time.monotonic()
                if identity:
                    self.seen[identity] = value
                    while len(self.seen) > 4096:
                        self.seen.popitem(last=False)
                    # Fan out only newly submitted, authorized public bridge frames.
                    packet = dict(id=int(getattr(value, 'id', 0)), **{'from': scope[1]},
                        to=0xffffffff, channel=scope[2], decoded=dict(portnum=1, text=text),
                        _radio_scope=scope[1:], _shared_public=True)
                    for recipient in list(self.leases):
                        self._event(recipient, ('packet', packet))
                result.append((True, value))
            except Exception as error:
                result.append((False, type(error).__name__))
            finally:
                completed.set()


def _local_listener(address):
    """Restrict Windows pipe instances to the owner and SYSTEM and reject remote clients."""
    import _winapi
    import ctypes
    from ctypes import wintypes
    from multiprocessing.connection import BUFSIZE, PipeConnection, PipeListener

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('descriptor', ctypes.c_void_p),
                    ('inherit', wintypes.BOOL)]

    class LocalPipe(PipeListener):
        def __init__(self):
            """Keep close and the unaccepted instance list serialized."""
            self.closed = threading.Event()
            self.handle_lock = threading.Lock()
            super().__init__(address)
            self.close_unaccepted = self.close
            self.close = self.stop

        def stop(self):
            """Allow a pending accept to release the handle it already owns."""
            self.closed.set()
            with self.handle_lock:
                self.close_unaccepted()

        def accept(self):
            """Wait in bounded intervals so server retirement cancels an idle accept."""
            with self.handle_lock:
                if self.closed.is_set():
                    raise OSError('Radio IPC listener closed')
                self._handle_queue.append(self._new_handle())
                handle = self._handle_queue.pop(0)
            try:
                try:
                    pending = _winapi.ConnectNamedPipe(handle, overlapped=True)
                except OSError as error:
                    if error.winerror != _winapi.ERROR_NO_DATA:
                        raise
                else:
                    while not self.closed.is_set():
                        status = _winapi.WaitForSingleObject(pending.event, 100)
                        if status == _winapi.WAIT_OBJECT_0:
                            pending.GetOverlappedResult(True)
                            break
                    else:
                        pending.cancel()
                        pending.GetOverlappedResult(True)
                if self.closed.is_set():
                    raise OSError('Radio IPC listener closed')
                return PipeConnection(handle)
            except BaseException:
                _winapi.CloseHandle(handle)
                raise

        def _new_handle(self, first=False):
            """Create a local-only instance with a protected security descriptor."""
            advapi = ctypes.WinDLL('advapi32', use_last_error=True)
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
            convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
            convert.restype = wintypes.BOOL
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree.restype = ctypes.c_void_p
            descriptor = ctypes.c_void_p()
            if not convert('D:P(A;;GA;;;OW)(A;;GA;;;SY)', 1, ctypes.byref(descriptor), None):
                raise ctypes.WinError(ctypes.get_last_error())
            attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
            flags = _winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED
            if first:
                flags |= _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE
            try:
                return _winapi.CreateNamedPipe(address, flags,
                    _winapi.PIPE_TYPE_MESSAGE | _winapi.PIPE_READMODE_MESSAGE | 8,
                    MAX_CONNECTIONS, BUFSIZE, BUFSIZE, _winapi.NMPWAIT_WAIT_FOREVER,
                    ctypes.addressof(attributes))
            finally:
                kernel.LocalFree(descriptor)
    return LocalPipe()


def _lock_endpoint_byte(handle, offset):
    """Bound Windows file-lock waits independently for each endpoint and purpose."""
    import msvcrt
    handle.seek(offset)
    deadline = time.monotonic() + 60
    while True:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError('Shared radio connection is busy') from error
            time.sleep(0.05)


def open_shared(selection, factory):
    """Elect an owner under a cross-process file lock before opening any hardware."""
    if os.name != 'nt':
        return factory()
    import secure_config
    from radio_ownership import endpoint, named_selection, radio_owner_name
    root = Path(os.environ['LOCALAPPDATA']) / 'MeshBridgeRadio'
    root.mkdir(parents=True, exist_ok=True)
    secure_config._private_acl(root, directory=True)
    identity = hashlib.sha256((str(root.resolve()).casefold() + repr(endpoint(selection))).encode()).hexdigest()[:32]
    address = r'\\.\pipe\MeshBridge.Radio.v1.' + identity
    with _registry:
        for key, owner in list(_owners.items()):
            if owner.stopped:
                _owners.pop(key, None)
    lock_path = root / (identity + '.lock')
    with lock_path.open('a+b') as election:
        _lock_endpoint_byte(election, 0)
        keypath = root / (identity + '.v1.key')
        if keypath.exists():
            auth = _credential(keypath.read_bytes(), False)
        else:
            auth = secrets.token_bytes(32)
            secure_config._atomic_write(keypath, _credential(auth, True))
        try:
            return RadioProxy(address, auth)
        except TimeoutError:
            raise
        except (OSError, EOFError):
            pass

        endpoint_guard = lock_path.open('a+b')
        try:
            # The old owner can close its pipe before the hardware releases COM/BLE/TCP.
            _lock_endpoint_byte(endpoint_guard, 1)
            interface = factory()
            # Inert fixtures retain the in-process ownership path and no IPC side effects.
            from meshtastic.mesh_interface import MeshInterface
            if not isinstance(interface, MeshInterface):
                return interface
            listener = owner = proxy = None
            try:
                listener = _local_listener(address)
                owner = RadioOwner(interface, listener, auth, endpoint_guard)
                endpoint_guard = None
                with _registry:
                    _owners[identity] = owner
                proxy = RadioProxy(address, auth)
                kind, target, port = endpoint(selection)
                target = (selection.get('target') or selection.get('address') or target).strip()
                number = getattr(interface.myInfo, 'my_node_num', None)
                user = (interface.nodesByNum or {}).get(number, {}).get('user', {})
                import psutil
                metadata = dict(pid=os.getpid(), created=psutil.Process().create_time(),
                    selection=named_selection(dict(kind=kind, target=target, port=port),
                                              radio_owner_name(user), number))
                owner.metadata_path = root / (identity + '.v1.owner')
                secure_config._atomic_write(owner.metadata_path, _credential(json.dumps(metadata).encode(), True))
                return proxy
            except BaseException:
                if proxy is not None:
                    with contextlib.suppress(Exception):
                        proxy.close()
                if owner is not None:
                    with _registry:
                        if _owners.get(identity) is owner:
                            _owners.pop(identity)
                    with contextlib.suppress(Exception):
                        owner._retire()
                else:
                    if listener is not None:
                        with contextlib.suppress(Exception):
                            listener.close()
                    with contextlib.suppress(Exception):
                        interface.close()
                raise
        finally:
            if endpoint_guard is not None:
                endpoint_guard.close()


def shared_selections():
    """Read protected live-owner hints without probing hardware or blocking the Qt thread on IPC."""
    if os.name != 'nt':
        return []
    import psutil
    root = Path(os.environ['LOCALAPPDATA']) / 'MeshBridgeRadio'
    if not root.is_dir():
        return []
    rows = []
    for file in list(root.glob('*.v1.owner'))[:64]:
        try:
            if file.stat().st_size > 16384:
                continue
            value = json.loads(_credential(file.read_bytes(), False))
            process = psutil.Process(value['pid'])
            if not process.is_running() or process.create_time() != value['created']:
                continue
            row = value['selection']
            from radio_ownership import endpoint
            endpoint(row)
            if not isinstance(row.get('label'), str) or len(row['label']) > 400:
                continue
            rows.append(row)
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            continue
    return rows


def self_check():
    """Exercise the actual packaged IPC/DPAPI/ACK surface with an inert SDK and no profile files."""
    from meshtastic.protobuf import channel_pb2, mesh_pb2
    credential = secrets.token_bytes(32)
    if _credential(_credential(credential, True), False) != credential:
        raise RuntimeError('Shared radio credential round trip failed')
    channel = channel_pb2.Channel(index=1, role=2)
    channel.settings.name = 'Check'; channel.settings.psk = b'c' * 32
    connected, acknowledged = threading.Event(), threading.Event()
    connected.set()
    calls = []
    def submit(data, **kwargs):
        """Record a native submission and synchronously generate an inert routing ACK."""
        calls.append(data)
        if kwargs.get('onResponse'):
            kwargs['onResponse'](dict(decoded=dict(routing=dict(errorReason='NONE', raw=mesh_pb2.Routing()))))
        return SimpleNamespace(id=len(calls))
    interface = SimpleNamespace(myInfo=SimpleNamespace(my_node_num=10),
        metadata=SimpleNamespace(firmware_version='2.8.2'), nodes={},
        nodesByNum={20: dict(user=dict(publicKey=b'a' * 32),
            position=mesh_pb2.Position(latitude_i=10000000))},
        localNode=SimpleNamespace(channels=[channel]), _wantExit=False,
        isConnected=connected, sendData=submit, sendHeartbeat=lambda: None, close=connected.clear)
    address = r'\\.\pipe\MeshBridge.SelfCheck.' + secrets.token_hex(16)
    listener = _local_listener(address)
    owner = RadioOwner(interface, listener, credential)
    first = second = None
    try:
        first, second = RadioProxy(address, credential), RadioProxy(address, credential)
        if not first.isConnected.is_set() or second.myInfo.my_node_num != 10:
            raise RuntimeError('Shared radio cache check failed')
        if second.nodesByNum[20]['position'] != {'latitudeI': 10000000}:
            raise RuntimeError('Shared radio position cache check failed')
        packet = first.send_guarded('sendData', (b'check',),
            dict(destinationId=20, portNum=1, wantAck=True, pkiEncrypted=True, publicKey=b'a' * 32,
                 onResponse=lambda packet: acknowledged.set()),
            lambda: True, private_scope=(10, 20, b'a' * 32))
        if packet.id != 1 or not acknowledged.wait(3) or len(calls) != 1:
            raise RuntimeError('Shared radio packet/ACK check failed')
        first.close(); first = None
        if not second.isConnected.is_set():
            raise RuntimeError('Independent radio lease was closed')
    finally:
        if first:
            first.close()
        if second:
            second.close()
        deadline = time.monotonic() + 3
        while connected.is_set() and time.monotonic() < deadline:
            time.sleep(.01)
        owner._retire()
    if connected.is_set():
        raise RuntimeError('Shared radio owner did not close')
