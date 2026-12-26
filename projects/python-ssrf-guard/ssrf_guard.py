"""SSRF guard for server-side URL fetching (isolated, defensive).

Defense in depth, because each single check has a known bypass:
1. Scheme allowlist (http/https only) and no embedded credentials.
2. Hostname must resolve — via an injected resolver — and *every*
   answer must be a public IP (blocks DNS returning one public and
   one private address).
3. IP literals are classified after normalizing IPv4-mapped IPv6,
   and non-canonical forms (decimal/octal/hex IPv4, 0x7f.1 style)
   are rejected outright instead of being "helpfully" parsed.
4. The validated IP is pinned: callers connect to the pinned address
   with the original Host/SNI, so a second DNS lookup (rebinding /
   TOCTOU) cannot swap in a private address.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

Resolver = Callable[[str], list[str]]


class BlockedUrl(ValueError):
    pass


@dataclass(frozen=True)
class PinnedTarget:
    scheme: str
    host: str
    port: int
    ip: str  # connect here; send Host: host, TLS SNI: host
    path: str


_NUMERIC_HOST = re.compile(r"^[0-9a-fx.]+$", re.IGNORECASE)


def _is_public(ip_text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip = ipaddress.ip_address(ip_text)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
        raise BlockedUrl(f"non-public address: {ip_text}")
    return ip


def validate_url(url: str, resolve: Resolver,
                 allowed_ports: frozenset[int] = frozenset({80, 443}),
                 ) -> PinnedTarget:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise BlockedUrl(f"scheme not allowed: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise BlockedUrl("embedded credentials are not allowed")
    host = parsed.hostname
    if not host:
        raise BlockedUrl("missing host")
    host = host.rstrip(".").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in allowed_ports:
        raise BlockedUrl(f"port not allowed: {port}")

    # IP literal? ip_address accepts only canonical forms; anything
    # numeric-looking that it rejects (2130706433, 0x7f000001, 127.1)
    # is an obfuscation attempt, not a hostname.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        ip = _is_public(host)
        return PinnedTarget(parsed.scheme, host, port, str(ip),
                            parsed.path or "/")
    if _NUMERIC_HOST.match(host) and any(c.isdigit() for c in host):
        raise BlockedUrl(f"non-canonical numeric host: {host!r}")
    if host == "localhost" or host.endswith(".localhost"):
        raise BlockedUrl("localhost is not allowed")

    answers = resolve(host)
    if not answers:
        raise BlockedUrl(f"host does not resolve: {host}")
    checked = [_is_public(a) for a in answers]  # ALL must be public
    return PinnedTarget(parsed.scheme, host, port, str(checked[0]),
                        parsed.path or "/")
