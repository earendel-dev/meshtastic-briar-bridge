"""Stream Meshtastic BLE candidates without ending discovery after the first radio."""
import asyncio

SERVICE_UUID = '6ba1b218-15a8-461f-9fa8-5dcae273eafd'


async def scan(seconds=8, on_found=None, name_prefix='meshtastic'):
    """Publish deduplicated advertisements immediately and retain late arrivals."""
    from bleak import BleakScanner
    rows = {}
    prefix = str(name_prefix or '').casefold()

    def detected(device, advertisement):
        """Accept service or explicit name hints without connecting or selecting."""
        name = str(advertisement.local_name or device.name or '')
        services = {str(value).lower() for value in (advertisement.service_uuids or [])}
        if SERVICE_UUID not in services and not name.casefold().startswith('meshtastic') and not (prefix and prefix in name.casefold()):
            return
        address = str(device.address)
        label = ''.join(char for char in name if char.isprintable())[:40] or 'Meshtastic'
        row = dict(kind='ble', target=address, address=address, label=f'{label} — {address} (BLE)')
        key = address.casefold()
        if rows.get(key) != row:
            rows[key] = row
            if on_found:
                on_found(dict(row))

    async with BleakScanner(detection_callback=detected):
        await asyncio.sleep(seconds)
    return list(rows.values())
