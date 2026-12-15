"""Explicit, non-elevated Windows Bluetooth power recovery."""
import asyncio
import sys


async def restart_bluetooth():
    """Restart the single system Bluetooth radio once Windows permits control."""
    if sys.platform != 'win32':
        return False
    from winrt.windows.devices.radios import Radio, RadioAccessStatus, RadioKind, RadioState
    radios = await asyncio.wait_for(Radio.get_radios_async(), timeout=6)
    bluetooth = [radio for radio in radios if radio.kind == RadioKind.BLUETOOTH]
    if len(bluetooth) != 1 or bluetooth[0].state not in (RadioState.ON, RadioState.OFF):
        return False
    access = await asyncio.wait_for(Radio.request_access_async(), timeout=12)
    if access != RadioAccessStatus.ALLOWED:
        return False
    radio = bluetooth[0]
    if radio.state == RadioState.ON:
        try:
            if not await _set_radio(radio, RadioState.OFF, RadioAccessStatus.ALLOWED):
                return False
            await asyncio.sleep(0.6)
        finally:
            restored = await _set_radio(radio, RadioState.ON, RadioAccessStatus.ALLOWED)
        return restored
    return await _set_radio(radio, RadioState.ON, RadioAccessStatus.ALLOWED)


async def _set_radio(radio, target, allowed):
    """Request a transition and check the observed adapter state."""
    status = await asyncio.wait_for(radio.set_state_async(target), timeout=6)
    if status != allowed:
        return False
    for _ in range(15):
        if radio.state == target:
            return True
        await asyncio.sleep(0.2)
    return radio.state == target
