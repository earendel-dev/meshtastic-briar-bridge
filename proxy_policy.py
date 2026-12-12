"""Validate loopback SOCKS endpoints without permitting implicit remote proxies."""
import ipaddress


def parse_proxy(value: str) -> str:
    """Return a numeric loopback host/port or reject an unsafe endpoint."""
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError('Invalid SOCKS endpoint')
    host, separator, text = value.strip().rpartition(':')
    if not separator or not text.isascii() or not text.isdecimal():
        raise ValueError('Invalid SOCKS endpoint')
    host = host.removeprefix('[').removesuffix(']')
    address = ipaddress.ip_address(host)
    port = int(text)
    if not address.is_loopback or not 1 <= port <= 65535:
        raise ValueError('A numeric loopback proxy is required')
    formatted = '[' + str(address) + ']' if address.version == 6 else str(address)
    return formatted + ':' + str(port)
