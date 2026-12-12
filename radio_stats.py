"""Session-only packet counters; a transport handoff is distinct from an ACK."""
import math
import threading
import time


class RadioStats:
    def __init__(self):
        """Initialize bounded acknowledgement tracking for one radio session."""
        self._lock = threading.Lock()
        self._pending = {}
        self._late = {}
        self.attempts = self.submitted = self.confirmed = self.failed = self.expired = 0
        self.last_sent_at = self.last_send_ms = self.last_ack_ms = None
        self._sequence = 0
        self.last_rssi = self.last_snr = self.last_rx_at = None

    def begin(self, expect_ack):
        """Count an attempt and reserve its acknowledgement token before sending."""
        with self._lock:
            self._sequence += 1
            token = self._sequence
            self.attempts += 1
            if expect_ack:
                self._expire()
                if len(self._pending) >= 500:
                    previous = next(iter(self._pending))
                    self._late[previous] = self._pending.pop(previous)
                    self.expired += 1
                    self._trim_late()
                self._pending[token] = time.monotonic()
            return token

    def accepted(self, token, elapsed):
        """Record SDK handoff without claiming that a recipient received it."""
        with self._lock:
            self.submitted += 1
            self.last_sent_at = time.time()
            self.last_send_ms = max(0, elapsed * 1000)

    def rejected(self, token):
        """Record a failed handoff and release any pending acknowledgement."""
        with self._lock:
            self._pending.pop(token, None)
            self.failed += 1

    def response(self, token, packet):
        """Count one routing response, ignoring malformed or duplicate callbacks."""
        if not isinstance(packet, dict):
            return
        decoded = packet.get('decoded', {})
        if not isinstance(decoded, dict):
            return
        routing = decoded.get('routing')
        if not isinstance(routing, dict):
            return
        # Protobuf omits the enum's default NONE value in JSON.
        reason = routing.get('errorReason', 'NONE')
        with self._lock:
            started = self._pending.pop(token, None)
            if started is None:
                started = self._late.pop(token, None)
                if started is not None:
                    self.expired -= 1
            if started is None:
                return
            self.last_ack_ms = max(0, (time.monotonic() - started) * 1000)
            if reason in ('NONE', 0):
                self.confirmed += 1
            else:
                self.failed += 1

    def _expire(self):
        """Move timed-out requests into a bounded late-response window."""
        now = time.monotonic()
        for token, started in list(self._pending.items()):
            if now - started >= 300:
                self._pending.pop(token)
                self._late[token] = started
                self.expired += 1
        self._trim_late()

    def _trim_late(self):
        """Keep late-response retention bounded even during a send burst."""
        while len(self._late) > 500:
            self._late.pop(next(iter(self._late)))

    def observe(self, packet):
        """Retain only primitive metrics from the latest actual received radio packet."""
        if not isinstance(packet, dict):
            return
        rssi, snr = packet.get('rxRssi'), packet.get('rxSnr')
        valid = lambda value, low, high: (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high)
        if not valid(rssi, -200, -1) and not valid(snr, -100, 100):
            return
        with self._lock:
            self.last_rssi = rssi if valid(rssi, -200, -1) else None
            self.last_snr = snr if valid(snr, -100, 100) else None
            stamp = packet.get('rxTime')
            self.last_rx_at = stamp if valid(stamp, 1, time.time() + 300) else time.time()

    def snapshot(self):
        """Return session counters and local timings without packet contents."""
        with self._lock:
            self._expire()
            return dict(attempts=self.attempts, submitted=self.submitted, confirmed=self.confirmed,
                        failed=self.failed, unconfirmed=self.expired, pending=len(self._pending),
                        last_sent_at=self.last_sent_at, last_send_ms=self.last_send_ms, last_ack_ms=self.last_ack_ms,
                        last_rssi=self.last_rssi, last_snr=self.last_snr, last_rx_at=self.last_rx_at)
