"""Optional local datagram bridge for a separate outbound client process."""

import errno
import hmac
import os
import socket
from collections import OrderedDict
from contextlib import contextmanager
from secrets import token_bytes
from threading import Event, Thread
from time import time

_CONTEXT = b"sp-security/outbound/v1\0"
_MESSAGE_SIZE = 8 + 16 + 32


def submit_outbound(path: str, credential: str) -> bool:
    payload = int(time()).to_bytes(8, "big") + token_bytes(16)
    proof = hmac.digest(credential.encode(), _CONTEXT + payload, "sha256")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as wire:
            wire.setblocking(False)
            return wire.sendto(payload + proof, path) == _MESSAGE_SIZE
    except OSError:
        return False


@contextmanager
def outbound_receiver(path: str, credential: str, accepted):
    """Bind exclusively. A pre-existing path is never removed or replaced."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as wire:
        wire.bind(path)
        stopped = Event()
        seen: OrderedDict[bytes, int] = OrderedDict()

        def listen():
            while not stopped.is_set():
                try:
                    message = wire.recv(_MESSAGE_SIZE + 1)
                except TimeoutError:
                    continue
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        continue
                    return
                if len(message) != _MESSAGE_SIZE:
                    continue
                payload, supplied = message[:-32], message[-32:]
                sent = int.from_bytes(payload[:8], "big")
                now = int(time())
                if abs(now - sent) > 30 or not hmac.compare_digest(
                    supplied, hmac.digest(credential.encode(), _CONTEXT + payload, "sha256")
                ):
                    continue
                while seen and next(iter(seen.values())) < now - 60:
                    seen.popitem(last=False)
                if payload in seen or len(seen) >= 8192:
                    continue
                seen[payload] = now
                accepted()

        try:
            os.chmod(path, 0o660)
            wire.settimeout(0.2)
            thread = Thread(target=listen, daemon=True, name="sp-security-outbound")
            thread.start()
            try:
                yield
            finally:
                stopped.set()
                thread.join(timeout=1)
        finally:
            os.unlink(path)
