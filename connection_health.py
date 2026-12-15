"""Local connection health helpers; never transmit LoRa chat packets."""
import ctypes
from ctypes import wintypes
import logging
import os
import socket

log = logging.getLogger(__name__)


class SystemAwake:
    """Keep the worker's system activity assertion until the bridge stops."""
    def __init__(self):
        """Initialize System Awake state and its owned resources."""
        self.active = False
        self._set_state = None

    def __enter__(self):
        """Acquire the scoped resource and return its context handle."""
        if os.name == 'nt':
            self._set_state = ctypes.WinDLL('kernel32', use_last_error=True).SetThreadExecutionState
            self._set_state.argtypes = [wintypes.DWORD]
            self._set_state.restype = wintypes.DWORD
            self.active = bool(self._set_state(0x80000001))
            if not self.active:
                log.warning('Windows did not grant the bridge a system-awake assertion')
        return self

    def __exit__(self, *_exc):
        """Release the scoped resource when the context exits."""
        if self.active:
            self._set_state(0x80000000)
            self.active = False


def tcp_keepalive(interface):
    """Probe a broken PC-to-radio TCP link, independent of the LoRa channel."""
    sock = getattr(interface, 'socket', None)
    if not isinstance(sock, socket.socket):
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, 'SIO_KEEPALIVE_VALS'):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 3000))
    except OSError as exc:
        log.debug('TCP keepalive unavailable: %s', exc)

def heartbeat_reply_supported(interface):
    """Use receive-idle failure detection only on firmware with local heartbeat replies."""
    import re
    value = getattr(getattr(interface, 'metadata', None), 'firmware_version', '')
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)', value) if isinstance(value, str) else None
    return bool(match and tuple(map(int, match.groups())) >= (2, 7, 24))
