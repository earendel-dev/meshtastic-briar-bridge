"""Bounded DNS-SD discovery of local Meshtastic PhoneAPI services.

Uses the same _meshtastic._tcp service as Meshtastic Desktop 2.8.4.
Advertisements are discovery hints, not authenticated radio identities.
No advertisements, files or long-lived discovery caches are created here.
"""
import asyncio
import ipaddress
import logging

from zeroconf import IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

log = logging.getLogger(__name__)
SERVICE = '_meshtastic._tcp.local.'


def local_endpoints(info, networks, excluded=()):
    """Reject multicast, off-subnet and our own addresses from untrusted DNS."""
    excluded = set(excluded) | {entry.get('ip') for entry in networks}
    if not 1 <= info.port <= 65535:
        return []
    result = []
    for text in info.parsed_addresses(IPVersion.V4Only):
        try:
            address = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if (text in excluded or address.is_multicast or address.is_unspecified
                or address.is_loopback or address.is_reserved):
            continue
        if any(address in entry['network'] and address not in (
                entry['network'].network_address, entry['network'].broadcast_address) for entry in networks):
            result.append((str(address), info.port))
            if len(result) >= 64:
                break
    return result


async def discover(networks, excluded=(), seconds=1.8, on_found=None):
    """Discover the current state for local radio service discovery."""
    interfaces = list(dict.fromkeys(entry['ip'] for entry in networks if entry.get('ip')))
    if not interfaces:
        return []
    zc = browser = None
    tasks, pending, services = set(), set(), {}
    semaphore = asyncio.Semaphore(8)
    removed = set()

    async def resolve(name):
        """Resolve the current state for local radio service discovery."""
        try:
            async with semaphore:
                info = AsyncServiceInfo(SERVICE, name)
                if await info.async_request(zc.zeroconf, 700) and name not in removed:
                    services[name] = local_endpoints(info, networks, excluded)
                    if on_found:
                        for host, port in services[name]:
                            on_found(dict(host=host, port=port, name=info.get_name()))
        except Exception:
            log.debug('Radio DNS-SD resolution failed')
        finally:
            pending.discard(name)

    def changed(zeroconf, service_type, name, state_change):
        """Schedule bounded service resolution or remove a withdrawn DNS-SD hint."""
        if state_change is ServiceStateChange.Removed:
            if len(removed) < 128:
                removed.add(name)
            services.pop(name, None)
            return
        removed.discard(name)
        if name in pending or len(tasks) >= 64 or len(services) >= 64:
            return
        pending.add(name)
        task = asyncio.create_task(resolve(name))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    try:
        zc = AsyncZeroconf(interfaces=interfaces, ip_version=IPVersion.V4Only)
        browser = AsyncServiceBrowser(zc.zeroconf, SERVICE, handlers=[changed])
        await asyncio.sleep(seconds)
        return sorted({endpoint for values in services.values() for endpoint in values})[:64]
    except (OSError, RuntimeError):
        log.debug('Radio DNS-SD unavailable; using LAN discovery')
        return []
    finally:
        if browser:
            await browser.async_cancel()
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*list(tasks), return_exceptions=True)
        if zc:
            await zc.async_close()
