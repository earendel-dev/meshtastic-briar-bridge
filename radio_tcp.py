"""PhoneAPI heartbeats and a single owner for TCP recovery.

Protocol reference: Meshtastic Desktop v2.8.4 HeartbeatSender/TcpTransport.
Nonce 1 is deliberately excluded: it requests mesh-wide NodeInfo traffic.
"""
import contextlib
import socket
import threading
import time

from google.protobuf.message import DecodeError
from meshtastic.protobuf import mesh_pb2
from meshtastic.stream_interface import MAX_TO_FROM_RADIO_SIZE
from meshtastic.tcp_interface import TCPInterface

from connection_health import tcp_keepalive, heartbeat_reply_supported


class HeartbeatMixin:
    def __init__(self, *args, **kwargs):
        """Initialize Heartbeat Mixin state and its owned resources."""
        self._last_radio_rx = time.monotonic()
        self._heartbeat_nonce = 2
        self._heartbeat_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def _handleFromRadio(self, fromRadioBytes):
        """Filter bad frames before SDK handling and count valid PhoneAPI activity."""
        if not 0 < len(fromRadioBytes) <= MAX_TO_FROM_RADIO_SIZE:
            return
        try:
            # The SDK prints rejected bytes and lets parsing errors escape its BLE reader.
            # Preflight the bounded protobuf before handing the raw frame to the SDK.
            mesh_pb2.FromRadio.FromString(fromRadioBytes)
        except DecodeError:
            return
        self._last_radio_rx = time.monotonic()
        return super()._handleFromRadio(fromRadioBytes)

    def sendHeartbeat(self):
        """Send a changing local PhoneAPI nonce, excluding zero and mesh-ping nonce one."""
        from radio_ownership import operation
        with operation(self), self._heartbeat_lock:
            if getattr(self, '_wantExit', False):
                return
            packet = mesh_pb2.ToRadio()
            packet.heartbeat.nonce = self._heartbeat_nonce
            self._heartbeat_nonce = 2 if self._heartbeat_nonce == 0xffffffff else self._heartbeat_nonce + 1
            self._sendToRadio(packet)


class RadioTCPInterface(HeartbeatMixin, TCPInterface):
    """Keep the SDK framing, with bounded I/O and session-owned reconnects."""
    def __init__(self, *args, **kwargs):
        """Initialize Radio TCPInterface state and its owned resources."""
        self._last_radio_rx = time.monotonic()
        self._radio_connect_timeout = kwargs.get('timeout', 25)
        super().__init__(*args, **kwargs)

    def myConnect(self):
        """Open the radio socket with bounded connect/read timeouts and TCP keepalive."""
        sock = socket.create_connection((self.hostname, self.portNumber), timeout=min(float(self._radio_connect_timeout), 30))
        try:
            sock.settimeout(5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.socket = sock
            self._last_radio_rx = time.monotonic()
            tcp_keepalive(self)
        except Exception:
            sock.close()
            raise

    def _writeBytes(self, data):
        """Write SDK framing only while this transport still owns an active session."""
        if not self._wantExit:
            super()._writeBytes(data)

    def _readBytes(self, length):
        """Read SDK bytes and measure liveness from inbound traffic only."""
        try:
            data = super()._readBytes(length)
        except socket.timeout:
            if heartbeat_reply_supported(self) and time.monotonic() - self._last_radio_rx >= 90:
                raise TimeoutError('Radio PhoneAPI inactive for 90 seconds')
            return None
        if data:
            self._last_radio_rx = time.monotonic()
        return data

    def _reconnect(self):
        # The SDK normally reopens sockets inside its reader/write threads.
        # The bridge owns recovery; competing reconnect loops can revive a
        # closed session or repeatedly replace one another's sockets.
        """Release the failed SDK connection and leave retries to the session owner."""
        if not self._wantExit:
            self._wantExit = True
            self.isConnected.clear()
            if self.socket:
                with contextlib.suppress(OSError):
                    self.socket.shutdown(socket.SHUT_RDWR)
            self._disconnected()
