"""Canonicalize client addresses after checking the original ingress peer."""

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


class CaptureOriginalPeer:
    """Capture the immediate peer before the host's proxy middleware runs."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("client"):
            scope["sp_security_original_peer"] = scope["client"][0]
        await self.app(scope, receive, send)
