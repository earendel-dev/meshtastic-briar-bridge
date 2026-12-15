"""Rate-limit fixed diagnostic notifications without retaining user identifiers."""
import time


NOTICES = (
    ('notify_radio_lost', 'Meshtastic connection lost'),
    ('notify_radio_restored', 'Meshtastic connection restored'),
    ('notify_send_errors', 'Message transfer failed'),
    ('notify_client_errors', 'Mobile connection problem'),
    ('notify_bridge_errors', 'Bridge operation failed'),
    ('notify_updates', 'Update available'),
)
NOTICE_TEXT = dict(NOTICES)


class NoticeThrottle:
    def __init__(self):
        """Track the last notification time for each fixed category."""
        self.last = {}

    def allow(self, key, preferences, ready=True):
        """Allow an enabled notification after the category cooldown."""
        if key not in NOTICE_TEXT or not ready or not preferences.get(key):
            return False
        now = time.monotonic()
        if now - self.last.get(key, float('-inf')) < 60:
            return False
        self.last[key] = now
        return True

