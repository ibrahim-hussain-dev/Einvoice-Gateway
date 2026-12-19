"""The gateway calls URLs that merchants chose. Without a check, a merchant could make it call addresses inside its own network."""

import ipaddress
import socket
from urllib.parse import urlsplit

from django.conf import settings


class UnsafeUrl(ValueError):
    pass


def resolve_addresses(host: str, port: int) -> set[str]:
    return {info[4][0] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)}


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global


def check_url(url: str) -> None:
    """Raises UnsafeUrl unless the URL is https and every address its host resolves to is a public one.

    With WEBHOOK_ALLOW_INSECURE (development only) http and private addresses are allowed, so a receiver on localhost works.
    Known gap: the host is looked up here and again when the request is made, so a hostile DNS server could change its
    answer in between. Closing that needs connecting to the checked address itself.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeUrl("The URL must start with https://")
    if not parts.hostname:
        raise UnsafeUrl("The URL has no host.")
    if parts.username or parts.password:
        raise UnsafeUrl("Do not put a user name or password in the URL.")
    if settings.WEBHOOK_ALLOW_INSECURE:
        return
    if parts.scheme != "https":
        raise UnsafeUrl("The URL must start with https://")
    try:
        addresses = resolve_addresses(parts.hostname, parts.port or 443)
    except OSError as error:
        raise UnsafeUrl("The host name could not be resolved.") from error
    if not addresses or not all(_is_public(address) for address in addresses):
        raise UnsafeUrl("The URL points to a private or internal address.")
