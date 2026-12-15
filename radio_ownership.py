"""Share one in-process PhoneAPI connection per explicit radio endpoint."""
from __future__ import annotations

import contextlib
import threading

_lock = threading.RLock()
_entries = {}


def endpoint(selection):
    """Normalize supported transport aliases without using mutable display labels."""
    kind = selection.get('kind')
    kind = 'tcp' if kind == 'wifi' else kind
    address = selection.get('target') or selection.get('address')
    if kind not in ('tcp', 'ble', 'serial') or not isinstance(address, str) or not address.strip():
        raise ValueError('An explicit radio endpoint is required')
    address = address.strip().casefold()
    if kind == 'ble':
        address = address.replace(':', '').replace('-', '')
    return kind, address, int(selection.get('port') or 4403) if kind == 'tcp' else 0


def merge_selections(*groups):
    """Keep one discovery row per explicit endpoint and prefer its verified name."""
    rows = {}
    ranks = {}
    for group in groups:
        for row in group:
            if not isinstance(row, dict):
                continue
            try:
                key = endpoint(row)
            except (TypeError, ValueError):
                continue
            source = row.get('discovery')
            if source == 'owner':
                rank = 3 if row.get('name') else 0
            elif source == 'verified':
                rank = 2 if row.get('name') else 0
            else:
                rank = 1 if row.get('label') else 0
            if rank >= ranks.get(key, -1):
                rows[key] = dict(row)
                ranks[key] = rank
    return list(rows.values())


def radio_owner_name(user):
    """Prefer the name configured on the radio, with a safe short-name fallback."""
    import unicodedata
    if not isinstance(user, dict):
        return ''
    for key in ('longName', 'shortName'):
        value = user.get(key)
        if isinstance(value, str):
            clean = ''.join(char for char in value
                            if char.isspace() or unicodedata.category(char) not in ('Cc', 'Cf'))
            name = ' '.join(clean.split())[:40]
            if name:
                return name
    return ''


def named_selection(selection, name, radio_id):
    """Label the confirmed owner while preserving transport fields used by each application."""
    kind, normalized, port = endpoint(selection)
    address = selection.get('target') or selection.get('address') or normalized
    endpoint_label = f'{address}:{port} (Wi-Fi)' if kind == 'tcp' else address
    row = dict(selection, name=name, radio_id=radio_id, discovery='owner')
    if not name and type(radio_id) is int and 0 < radio_id < 0xffffffff:
        name = f'!{radio_id:08x}'
    row['label'] = f'{name} — {endpoint_label}' if name else endpoint_label
    return row


def acquire(selection, factory):
    """Lease the existing healthy interface or create one owned SDK connection."""
    key = endpoint(selection)
    while True:
        with _lock:
            previous = _entries.get(key)
            interface = previous['interface'] if previous else None
        if previous is not None and interface is None:
            if not previous['opened'].wait(60):
                raise TimeoutError('Radio connection is still opening')
            continue

        # A shared proxy checks readiness over IPC, potentially behind another SDK call.
        healthy = False
        if interface is not None and not getattr(interface, '_wantExit', False):
            connected = getattr(interface, 'isConnected', None)
            with contextlib.suppress(OSError, EOFError):
                healthy = connected is None or connected.is_set()
        with _lock:
            if _entries.get(key) is not previous or (previous and previous['interface'] is not interface):
                continue
            if interface is not None:
                if healthy and not getattr(interface, '_wantExit', False):
                    previous['users'] += 1
                    return interface
                interface._meshbridge_retired = True
            entry = dict(interface=None, users=0, selection=dict(selection),
                         operation=threading.RLock(), opened=threading.Event())
            _entries[key] = entry
            break
    # Never hold the registry lock through SDK I/O or block unrelated GUI discovery.
    try:
        if previous:
            with previous['operation'], contextlib.suppress(Exception):
                previous['interface'].close()
        from radio_shared import open_shared
        interface = open_shared(selection, factory)
    except BaseException:
        with _lock:
            if _entries.get(key) is entry:
                _entries.pop(key)
            entry['opened'].set()
        raise
    with _lock:
        entry['interface'], entry['users'] = interface, 1
        entry['opened'].set()
    return interface


def release(interface):
    """Close a pooled connection only after its last view or bridge releases it."""
    if interface is None:
        return
    with _lock:
        if getattr(interface, '_meshbridge_retired', False) is True:
            return
        match = next(((key, entry) for key, entry in _entries.items()
                      if entry['interface'] is interface), None)
        if match is None:
            key, entry = None, None
        else:
            key, entry = match
            entry['users'] -= 1
            if entry['users']:
                return
            entry['interface'] = None
            entry['opened'].clear()
        interface._meshbridge_retired = True
    _close_retired(interface, key, entry)


def _close_retired(interface, key, entry):
    """Keep an endpoint pending until its old socket closes, without holding the registry mutex."""
    try:
        with entry['operation'] if entry else contextlib.nullcontext():
            interface.close()
    finally:
        if entry:
            with _lock:
                if _entries.get(key) is entry:
                    _entries.pop(key)
                entry['opened'].set()


def active_selections():
    """Return endpoint hints so discovery avoids probing an already connected radio."""
    with _lock:
        rows = []
        for (kind, target, port), entry in _entries.items():
            target = entry['selection'].get('target') or entry['selection'].get('address') or target
            interface = entry['interface']
            if interface is None:
                continue
            if getattr(interface, '_meshbridge_shared', False) is True:
                if interface._wantExit:
                    continue
                row = dict(entry['selection'], kind=kind, target=target, port=port)
                rows.append(row)
                continue
            number = getattr(getattr(interface, 'myInfo', None), 'my_node_num', None)
            user = (getattr(interface, 'nodesByNum', {}) or {}).get(number, {}).get('user', {})
            rows.append(named_selection(dict(kind=kind, target=target, port=port),
                                        radio_owner_name(user), number))
    from radio_shared import shared_selections
    return merge_selections(rows, shared_selections())


def invalidate(interface):
    """Retire a failed shared interface so every owner can acquire a fresh connection."""
    if getattr(interface, '_meshbridge_shared', False) is True:
        interface.invalidate()
    with _lock:
        if getattr(interface, '_meshbridge_retired', False) is True:
            return
        key = next((key for key, entry in _entries.items() if entry['interface'] is interface), None)
        entry = _entries.get(key) if key is not None else None
        if entry:
            entry['interface'] = None
            entry['opened'].clear()
        interface._meshbridge_retired = True
    _close_retired(interface, key, entry)


@contextlib.contextmanager
def operation(interface):
    """Serialize application SDK mutations shared by chat and forwarding owners."""
    with _lock:
        entry = next((entry for entry in _entries.values() if entry['interface'] is interface), None)
    mutex = entry['operation'] if entry else contextlib.nullcontext()
    with mutex:
        yield
