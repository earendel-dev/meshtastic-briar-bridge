"""Validated desktop preferences, independent of bridge route choices."""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class AppPreferences:
    notifications: bool = False
    close_to_tray: bool = False
    start_at_login: bool = False
    stay_awake: bool = False
    notify_radio_lost: bool = False
    notify_radio_restored: bool = False
    notify_send_errors: bool = False
    notify_client_errors: bool = False
    notify_bridge_errors: bool = False
    notify_updates: bool = False

    @classmethod
    def from_config(cls, value):
        """Validate stored preferences and supply compatible defaults."""
        if not isinstance(value, dict):
            value = {}
        return cls(**{name: value.get(name) is True for name in cls.__dataclass_fields__})

    def values(self):
        """Return JSON-compatible preferences for the protected profile."""
        return asdict(self)
