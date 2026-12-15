"""Category selection and bounded, anonymous JSON export."""
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile


CATEGORIES = (
    ('all', 'All events'), ('system', 'System events'), ('connections', 'Connections'),
    ('bridge', 'Bridge activity'), ('problems', 'Errors and warnings'), ('updates', 'Updates'),
)
LEVELS = frozenset(('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'))


def category(event_type):
    """Map fixed event types to journal categories."""
    if event_type.startswith(('updates_', 'updates.', 'tor_updates', 'tor_signature')):
        return 'updates'
    if event_type.startswith(('radio_', 'admin_radio_', 'link.', 'native_', 'tor_runtime.',
                              'phone_discovery.', 'connection_health.', 'internet_client.')):
        return 'connections'
    if event_type.startswith(('bridge_', 'bridge.', 'relay.', 'route_', 'restore_', 'forward',
                             'public_', 'public_bridge.', 'queue_', 'delivery.', 'gui.core.desktop.')):
        return 'bridge'
    return 'system'


def matches(entry, selected):
    """Select a category or any warning or error."""
    if selected == 'problems':
        return entry['level'] in ('WARNING', 'ERROR', 'CRITICAL')
    return selected in ('all', entry['category'])


def export_json(path, selected, records, dropped):
    """Atomically write sanitized records. Raw rendered journal lines stay in the GUI."""
    path = Path(path)
    handle = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=path.parent, delete=False)
    try:
        with handle:
            json.dump(dict(schema_version=1, filter=selected, overwritten=dropped,
                           events=[entry for entry, _ in records if matches(entry, selected)]),
                      handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def record(timestamp, event_type, level, **diagnostics):
    """Build one exportable event from fixed metadata."""
    return dict(timestamp=datetime.fromisoformat(timestamp).isoformat(timespec='milliseconds'),
                category=category(event_type), type=event_type,
                level=level if level in LEVELS else 'INFO', diagnostics=diagnostics)

