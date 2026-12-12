"""Reuse verified radio discovery while excluding every active PhoneAPI endpoint."""
import asyncio
from radio_client import search_ble, search_serial, search_wifi
from radio_ownership import active_selections, merge_selections


def discover(kind, on_found=None):
    """Search one explicit transport without interrupting bridge or administrator leases."""
    if kind == 'wifi':
        return asyncio.run(search_wifi(on_found=on_found))
    if kind == 'ble':
        return asyncio.run(search_ble(on_found=on_found))
    if kind == 'serial':
        active = [row for row in active_selections() if row['kind'] == 'serial']
        return merge_selections(active, search_serial())
    raise ValueError('Unsupported search')
