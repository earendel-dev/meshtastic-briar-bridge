"""Physical-interface discovery policy adapted from MeshBridge under its retained MIT notice."""
import ipaddress
import os
import socket
import subprocess
from typing import List
import quiet_spawn

_VIRTUAL_IFACE_HINTS = (
    "vmware", "vmnet", "virtualbox", "vbox", "hyper-v", "vethernet",
    "virtual", "docker", "wsl", "loopback", "openvpn", "tap-",
    "tap windows", "tap-windows", "wireguard", "tailscale", "zerotier",
    "hamachi", "radmin", "npcap", "bluetooth", "teredo", "isatap",
    "vpn", "tunnel",
)


def _is_virtual_iface(name: str, description: str = "") -> bool:
    """True for adapters that can never host a Meshtastic radio.

    The check looks at the adapter *name* and at the driver description
    Windows reports, because a VPN tunnel is often named by a bare code
    (the VPN's Wintun adapter is just "wwan99") while its description still
    says "Wintun Tunnel".  Without the description such an adapter stayed in
    the sweep and added a whole /24 of dead addresses to every search.
    """
    low = f"{name} {description}".lower()
    return any(hint in low for hint in _VIRTUAL_IFACE_HINTS)


def _iface_descriptions() -> dict:
    """Adapter name -> driver description (Windows only, best effort).

    psutil knows adapter names but not what driver backs them, so a tunnel
    with a code-like name is indistinguishable from a real NIC.  Windows
    itself reports the description ("Wintun Tunnel", "Intel(R) Wi-Fi", …),
    which is what lets the search recognise it.  A missing or unreadable
    answer is not an error: the caller simply keeps the name-only check.
    """
    if os.name != "nt":
        return {}
    # WMI is used instead of Get-NetAdapter: the console PowerShell starts
    # with is in the OEM code page, so adapter names written in Russian come
    # back as broken bytes and would never match psutil's names.  WMI hands
    # the strings to Python as real Unicode.
    try:
        completed = subprocess.run(
            [quiet_spawn.system_powershell(), "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
             "Get-CimInstance Win32_NetworkAdapter | ForEach-Object { "
             "$_.NetConnectionID + '|' + $_.Name }"],
            capture_output=True, timeout=15, **quiet_spawn.hide_options())
        text = completed.stdout.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return {}
    described = {}
    for line in text.splitlines():
        name, _, description = line.partition("|")
        if name.strip():
            described[name.strip()] = description.strip()
    return described


def connected_networks() -> List[dict]:
    """Enumerate only the networks this computer is connected to.

    The old scan took every IPv4 address psutil could see, including down
    VMware/TAP adapters, and probed a /24 around each one.  That is both slow
    and pointless.  Here we keep adapters that are up and have a usable IPv4
    address, prefer physical adapters and fall back to virtual ones only when
    nothing else is available.  The returned CIDR is what gets scanned next.
    """
    try:
        import psutil  # type: ignore
    except Exception:  # noqa: BLE001
        return []

    try:
        stats = psutil.net_if_stats()
        if_addrs = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001
        return []

    # Read the driver descriptions once: they are what marks a tunnel whose
    # adapter name is only a code ("wwan99") as virtual.
    descriptions = _iface_descriptions()

    physical: List[dict] = []
    virtual: List[dict] = []

    for name, addrs in if_addrs.items():
        st = stats.get(name)
        if st is not None and not st.isup:
            continue  # adapter is down: never scan its stale address

        for snic in addrs:
            if getattr(snic, "family", None) != socket.AF_INET:
                continue
            try:
                ip = ipaddress.IPv4Address(snic.address)
            except ValueError:
                continue
            if (ip.is_loopback or ip.is_link_local or ip.is_unspecified
                    or ip.is_multicast):
                continue
            # 198.18.0.0/15 is reserved for benchmarking and is the default
            # address range of tunnel/VPN adapters (Wintun, WireGuard).  No
            # router or radio ever lives there.
            if ip in ipaddress.IPv4Network("198.18.0.0/15"):
                continue

            mask = getattr(snic, "netmask", None)
            try:
                iface = ipaddress.IPv4Interface(f"{ip}/{mask}")
            except ValueError:
                continue

            net = iface.network
            if net.prefixlen < 24:
                # A /16 would mean probing tens of thousands of hosts.
                # Stay inside the /24 that contains this interface.
                net = ipaddress.IPv4Network(f"{ip}/24", strict=False)

            entry = {"iface": name, "ip": str(ip), "cidr": str(net),
                     "network": net}
            bucket = virtual if _is_virtual_iface(
                name, descriptions.get(name, "")) else physical
            if all(other["cidr"] != entry["cidr"] for other in bucket):
                bucket.append(entry)

    return physical or virtual
