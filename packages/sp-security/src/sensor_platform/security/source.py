"""Canonicalize client addresses after checking the original ingress peer."""

import os
import socket
from ipaddress import IPv6Address, ip_address


def canonical_address(value: str) -> str | None:
    if not value or "%" in value:
        return None
    try:
        address = ip_address(value)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


def trusted_source(peer: str, forwarded: list[str], trusted_peers: frozenset[str]) -> str | None:
    if canonical_address(peer) not in trusted_peers or len(forwarded) != 1:
        return None
    return canonical_address(forwarded[0].strip())


def configured_proxy_peers(extra: frozenset[str] = frozenset()) -> frozenset[str]:
    """Exact ingress peers from configured addresses and current service-name lookups.

    A forwarded header is ignored unless the socket peer is one of these addresses.
    A name that does not resolve adds no peer. Names are not subnets or wildcards.
    """
    peers = set(extra)
    for value in os.getenv("SP_SECURITY_TRUSTED_PROXY_IPS", "").split(","):
        address = canonical_address(value.strip())
        if address is not None:
            peers.add(address)
    for name in os.getenv("SP_SECURITY_TRUSTED_PROXY_HOSTS", "").split(","):
        host = name.strip()
        if not host or len(host) > 253 or not all(part and part.replace("-", "").isalnum() for part in host.split(".")):
            continue
        try:
            found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError:
            continue
        for info in found:
            address = canonical_address(info[4][0])
            if address is not None:
                peers.add(address)
    return frozenset(peers)


class CaptureOriginalPeer:
    """Capture the immediate peer before the host's proxy middleware runs."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("client"):
            scope["sp_security_original_peer"] = scope["client"][0]
        await self.app(scope, receive, send)
