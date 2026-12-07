"""Elect one SQLite telemetry writer and relay worker events over a local socket."""

import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import time
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread

from .audit import AuditEvent
from .source import canonical_address
from .usage import Failure, PolicyGap, UsageCollector, Use

log = logging.getLogger(__name__)
Packet = Use | Failure | AuditEvent | PolicyGap
_CREDENTIAL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_EPOCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_MAX_PACKET = 2048
_RELAY_TIMEOUT = 15
_POLL = 0.05


class DomainCollector(UsageCollector):
    """Worker-facing collector with a single file-lock-protected batch writer."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        database = Path(self.store.engine.url.database or "").resolve()
        stem = hashlib.sha256(os.fsencode(database.name)).hexdigest()[:12]
        self.lock_path = database.parent / f".sp-{stem}.lock"
        self.socket_path = str(database.parent / f".sp-{stem}.sock")
        self.status_path = database.parent / f".sp-{stem}.status"
        self.relay: Queue[Packet] = Queue(maxsize=self.queue.maxsize)
        self.denial_relay: Queue[Packet] = Queue(maxsize=self.denial.maxsize)
        self.protected_relay: Queue[Packet] = Queue(maxsize=self.protected.maxsize)
        self.relay_stop = Event()
        self.relay_thread: Thread | None = None
        self.is_owner = False
        self.worker_dropped = 0
        self._drop_lock = Lock()
        self.relay_key = b""
        self.continuity_unknown = False

    def _drop(self, count=1):
        with self._drop_lock:
            self.worker_dropped += count
            if count:
                self.loss_observed = True

    def flush_ready(self) -> None:
        if self.is_owner:
            while True:
                event = self._next_relay_event()
                if event is None:
                    break
                UsageCollector.submit(self, event)
        UsageCollector.flush_ready(self)

    def submit(self, event: Packet) -> None:
        if isinstance(event, Failure):
            target = self.denial_relay
        elif isinstance(event, (AuditEvent, PolicyGap)):
            target = self.protected_relay
        else:
            target = self.relay
        try:
            target.put_nowait(event)
        except Full:
            self._drop()

    def start(self) -> None:
        self.started_at = datetime.now(UTC)
        self.relay_stop.clear()
        self.relay_thread = Thread(target=self._coordinate, name="sp-security-domain", daemon=True)
        self.relay_thread.start()

    def stop(self) -> None:
        self.relay_stop.set()
        if self.relay_thread is not None:
            self.relay_thread.join()

    def _encode(self, event: Packet) -> bytes:
        if isinstance(event, AuditEvent):
            value = ["audit", event.model_dump(mode="json")]
        elif isinstance(event, Failure):
            payload = asdict(event)
            if event.occurred_at is not None:
                payload["occurred_at"] = event.occurred_at.isoformat()
            value = ["failure", payload]
        elif isinstance(event, PolicyGap):
            value = ["policy", {
                "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
                "principal_id": event.principal_id,
                "credential_id": event.credential_id,
            }]
        else:
            payload = asdict(event)
            if event.occurred_at is not None:
                payload["occurred_at"] = event.occurred_at.isoformat()
            value = ["use", payload]
        data = json.dumps(value, separators=(",", ":")).encode()
        return hmac.digest(self.relay_key, data, "sha256") + data

    def _receive(self, receiver: socket.socket) -> None:
        # Bound each pass so a busy peer cannot starve ownership and shutdown.
        for _ in range(128):
            try:
                packet = receiver.recv(_MAX_PACKET + 1)
            except BlockingIOError:
                return
            tag, data = packet[:32], packet[32:]
            if len(packet) > _MAX_PACKET or not hmac.compare_digest(
                tag, hmac.digest(self.relay_key, data, "sha256")
            ):
                continue
            try:
                kind, fields = json.loads(data)
                if kind == "use":
                    address = fields["address"]
                    credential_id = fields["credential_id"]
                    if not isinstance(credential_id, str) or _CREDENTIAL_ID.fullmatch(credential_id) is None:
                        continue
                    generation, epoch = fields.get("generation"), fields.get("epoch")
                    when = fields.get("occurred_at")
                    if when is not None and not isinstance(when, str):
                        continue
                    occurred = datetime.fromisoformat(when) if isinstance(when, str) else None
                    peer = canonical_address(address) if address else None
                    if generation is None and epoch is None:
                        event = Use(credential_id, peer, None, None, occurred)
                    elif (
                        type(generation) is int and 1 <= generation <= 1_000_000
                        and isinstance(epoch, str) and _EPOCH.fullmatch(epoch)
                    ):
                        event = Use(credential_id, peer, generation, epoch, occurred)
                    else:
                        continue
                elif kind == "failure" and fields.get("status") in {401, 403}:
                    when = fields.get("occurred_at")
                    denied = fields["status"] == 403
                    observed = fields.get("reason_observed", True)
                    event = Failure(
                        fields["status"],
                        datetime.fromisoformat(when) if isinstance(when, str) else None,
                        fields.get("protocol") or "https",
                        fields.get("mechanism"),
                        fields.get("operation") or "operation.other",
                        fields.get("reason"),
                        fields.get("source"),
                        fields.get("principal_id") if denied else None,
                        fields.get("credential_id") if denied else None,
                        fields.get("service_id"),
                        bool(observed) if isinstance(observed, bool) else True,
                    )
                elif kind == "policy" and isinstance(fields, dict):
                    when = fields.get("occurred_at")
                    event = PolicyGap(
                        datetime.fromisoformat(when) if isinstance(when, str) else None,
                        fields.get("principal_id"), fields.get("credential_id"),
                    )
                elif kind == "audit":
                    event = AuditEvent.model_validate(fields)
                else:
                    continue
            except (ValueError, KeyError, TypeError):
                continue
            super().submit(event)

    def _elect(self, lock, stack: ExitStack) -> socket.socket | None:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        stack.callback(fcntl.flock, lock, fcntl.LOCK_UN)
        receiver = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        stale_socket = Path(self.socket_path)
        if stale_socket.is_socket():
            stale_socket.unlink()
        receiver.bind(self.socket_path)
        stack.callback(Path(self.socket_path).unlink, missing_ok=True)
        os.chmod(self.socket_path, 0o600)
        receiver.setblocking(False)
        previous = self._read_published()
        if previous and previous.get("running"):
            self.continuity_unknown = True
            self.loss_observed = True
        super().start()
        stack.callback(self._publish_coverage, running=False)
        # Hold the file lock until the writer has finished, including its last flush.
        stack.callback(super().stop, wait=True)
        self.is_owner = True
        return receiver

    def _coordinate(self) -> None:
        pending = None
        try:
            with ExitStack() as stack:
                flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                fd = os.open(self.lock_path, flags, 0o600)
                stack.callback(os.close, fd)
                sender = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
                sender.setblocking(False)
                receiver = None
                published = 0.0
                while True:
                    if self.relay_stop.is_set():
                        if receiver is not None:
                            self._receive(receiver)
                        pending = self._forward(sender, receiver, pending, stopping=True)
                        return
                    if receiver is None:
                        receiver = self._elect(fd, stack)
                    if receiver is not None:
                        self._receive(receiver)
                        if time.monotonic() - published >= 1:
                            self._publish_coverage()
                            published = time.monotonic()
                    pending = self._forward(sender, receiver, pending)
                    self.relay_stop.wait(_POLL)
        except OSError:
            log.warning("SP Security collector relay unavailable")
        finally:
            self.is_owner = False
            self._drop(
                self.relay.qsize() + self.denial_relay.qsize()
                + self.protected_relay.qsize() + int(pending is not None)
            )
            for target in (self.protected_relay, self.relay, self.denial_relay):
                while True:
                    try:
                        target.get_nowait()
                    except Empty:
                        break

    def _next_relay_event(self) -> Packet | None:
        for target in (self.protected_relay, self.relay, self.denial_relay):
            try:
                return target.get_nowait()
            except Empty:
                continue
        return None

    def _forward(self, sender, receiver, pending, *, stopping=False):
        for _ in range(128 if not stopping else self.relay.maxsize + 1):
            if pending is None:
                pending_event = self._next_relay_event()
                if pending_event is None:
                    return None
                pending = (pending_event, time.monotonic() + _RELAY_TIMEOUT)
            event, deadline = pending
            if receiver is not None:
                super().submit(event)
            else:
                try:
                    packet = self._encode(event)
                    if len(packet) > _MAX_PACKET:
                        self._drop()
                    else:
                        sender.sendto(packet, self.socket_path)
                except OSError:
                    if not stopping and time.monotonic() < deadline:
                        return pending
                    self._drop()
            pending = None
        return pending

    def _publish_coverage(self, *, running=True):
        temporary = self.status_path.with_suffix(".tmp")
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
            with os.fdopen(os.open(temporary, flags, 0o600), "w") as status:
                json.dump({
                    "observed_at": time.time(), "running": running,
                    "continuity_unknown": self.continuity_unknown, **super().coverage(),
                }, status, default=str)
            os.replace(temporary, self.status_path)
        except OSError:
            log.warning("SP Security collector status unavailable")

    def _read_published(self):
        try:
            with os.fdopen(os.open(self.status_path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as status:
                result = json.loads(status.read(4096))
            return result if isinstance(result, dict) else None
        except (OSError, ValueError):
            return None

    def coverage(self) -> dict:
        result = super().coverage()
        continuity_unknown = self.continuity_unknown
        if not self.is_owner:
            current = self._read_published()
            try:
                if not current or not current["running"] or abs(time.time() - current["observed_at"]) > 3:
                    raise ValueError("stale coverage")
                result = {key: current[key] for key in result}
                continuity_unknown = current.get("continuity_unknown", False)
            except (ValueError, KeyError, TypeError):
                result["collection_status"] = "collector relay unavailable"
        if self.worker_dropped and result["collection_status"] == "collecting":
            result["collection_status"] = "partial coverage"
        return {
            **result, "collector_owner": self.is_owner,
            "worker_dropped_since_start": self.worker_dropped,
            "collector_continuity_unknown": continuity_unknown,
        }
