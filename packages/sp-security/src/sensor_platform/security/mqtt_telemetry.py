"""MQTT authentication evidence for the existing usage and audit collectors.

The plugin reports accepted connections and authentication denials. This module
publishes the credential snapshot, checks datagrams, and submits ``Use`` or
``Failure`` records. It does not decide authentication or authorization.

A denial whose client id is null never reaches ``MOSQ_EVT_DISCONNECT``. Those
attempts are not reconstructed. A denial reason is recorded only when the
client presented no username. The password is not part of any datagram.
"""

from __future__ import annotations

import hmac
import json
import mmap
import os
import socket
import struct
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from .source import canonical_address
from .usage import Failure, UsageCollector, Use

CONTEXT = b"sp-mqtt-telemetry/v1\0"
MAGIC = b"SPM1"
CAPACITY = 1024
USERNAME_LEN = 128
REFERENCE_LEN = 192
STATE_EMPTY = 0
STATE_STABLE = 1
STATE_ROTATING = 2
STATE_EXCLUDED = 3
HEADER = struct.Struct("<4sII4x")
SLOT = struct.Struct("<QB7x128s192s")
PAYLOAD = struct.Struct("<BB16sQQB128sB45sHB192sBQQQQQQQQ")
KIND_CONNECT = 1
KIND_DENIAL = 2
KIND_BEACON = 3
KIND_SESSION = 4
MAX_CLIENTS = 4096
MAX_LIST_BYTES = 1_048_576
OPEN_ROTATIONS = 32
EXCLUDED_LIMIT = 32
REPLAY_LIMIT = 64
BEACON_GAP = timedelta(seconds=30)
UNATTRIBUTED = "unattributed"
EXCLUDED = "excluded"

ListClients = Callable[[], Any]
Command = Callable[[dict[str, Any]], dict[str, Any]]
CredentialFor = Callable[[str, str], str | None]
UsernameFor = Callable[[str], str | None]


def _pad(value: str, size: int) -> bytes:
    encoded = value.encode()
    if len(encoded) > size:
        raise ValueError("field exceeds the fixed snapshot width")
    return encoded.ljust(size, b"\0")


def _text(value: bytes) -> str:
    return value.split(b"\0", 1)[0].decode()


def reference_for(username: str, reference: str) -> str | None:
    """Return a usable reference, or None when it does not name that username."""
    if reference == UNATTRIBUTED:
        return UNATTRIBUTED
    if reference == EXCLUDED:
        return EXCLUDED
    prefix = username + "/"
    if username and reference.startswith(prefix) and reference != prefix:
        return reference
    return None


class Snapshot:
    """Fixed seqlock table shared with the broker plugin."""

    def __init__(self, path: Path):
        self.path = path
        expected = HEADER.size + CAPACITY * SLOT.size
        if not path.exists() or path.stat().st_size != expected:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o640)
            try:
                os.ftruncate(fd, expected)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, HEADER.pack(MAGIC, CAPACITY, SLOT.size))
            finally:
                os.close(fd)
            os.chmod(path, 0o640)
        self._fd = os.open(path, os.O_RDWR)
        self.map = mmap.mmap(self._fd, expected)
        self._index: dict[str, int] = {}
        self._load_index()

    def close(self) -> None:
        if self.map is not None:
            self.map.close()
            self.map = None
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def sync(self) -> None:
        self.map.flush()

    def _load_index(self) -> None:
        self._index.clear()
        for index in range(CAPACITY):
            _seq, state, username, _reference = SLOT.unpack_from(self.map, self._offset(index))
            if state != STATE_EMPTY:
                name = _text(username)
                if name:
                    self._index[name] = index

    def _offset(self, index: int) -> int:
        return HEADER.size + index * SLOT.size

    def read(self, username: str) -> tuple[int, str]:
        """Return ``(state, reference)``. A torn slot reads as empty."""
        index = self._index.get(username)
        if index is None:
            return STATE_EMPTY, ""
        offset = self._offset(index)
        for _ in range(3):
            seq, state, stored, reference = SLOT.unpack_from(self.map, offset)
            seq_after = struct.unpack_from("<Q", self.map, offset)[0]
            if seq == seq_after and seq % 2 == 0 and _text(stored) == username:
                return state, _text(reference)
        return STATE_EMPTY, ""

    def publish(self, username: str, reference: str, state: int) -> bool:
        if len(username.encode()) > USERNAME_LEN or len(reference.encode()) > REFERENCE_LEN:
            return False
        index = self._index.get(username)
        if index is None:
            if state == STATE_EMPTY:
                return True
            for candidate in range(CAPACITY):
                seq, existing, stored, _reference = SLOT.unpack_from(self.map, self._offset(candidate))
                if existing == STATE_EMPTY or not _text(stored):
                    index = candidate
                    break
                del seq
            if index is None:
                return False
        offset = self._offset(index)
        seq = struct.unpack_from("<Q", self.map, offset)[0]
        if seq % 2 == 1:
            seq += 1
        seq += 1
        SLOT.pack_into(self.map, offset, seq, state, _pad(username, USERNAME_LEN), _pad(reference, REFERENCE_LEN))
        struct.pack_into("<Q", self.map, offset, seq + 1)
        if state == STATE_EMPTY:
            self._index.pop(username, None)
        else:
            self._index[username] = index
        self.sync()
        return True


def seal(key: bytes, payload: bytes) -> bytes:
    return hmac.new(key, CONTEXT + payload, sha256).digest() + payload


def open_datagram(key: bytes, packet: bytes) -> tuple[Any, ...] | None:
    if len(packet) != 32 + PAYLOAD.size:
        return None
    digest, payload = packet[:32], packet[32:]
    if not hmac.compare_digest(digest, hmac.new(key, CONTEXT + payload, sha256).digest()):
        return None
    return PAYLOAD.unpack(payload)


def encode_datagram(
    *,
    kind: int,
    instance: bytes,
    sequence: int,
    occurred_ms: int,
    username: str,
    address: str,
    port: int,
    reference: str,
    counters: tuple[int, int, int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0, 0, 0),
) -> bytes:
    user = username.encode()
    peer = address.encode()
    ref = reference.encode()
    if len(user) > USERNAME_LEN or len(peer) > 45 or len(ref) > REFERENCE_LEN or len(instance) != 16:
        raise ValueError("datagram field exceeds its fixed width")
    return PAYLOAD.pack(
        1, kind, instance, sequence, occurred_ms, len(user), user.ljust(USERNAME_LEN, b"\0"),
        len(peer), peer.ljust(45, b"\0"), port, len(ref), ref.ljust(REFERENCE_LEN, b"\0"),
        0, *counters,
    )


class RotationStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def migrate(self) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_mqtt_rotation (
                    username TEXT PRIMARY KEY,
                    previous_reference TEXT NOT NULL,
                    new_reference TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    opened_at TEXT NOT NULL
                )
            """))

    def open_count(self) -> int:
        with self.engine.connect() as db:
            return int(db.scalar(text("SELECT COUNT(*) FROM sp_security_mqtt_rotation")) or 0)

    def get(self, username: str) -> dict | None:
        with self.engine.connect() as db:
            row = db.execute(text("""
                SELECT username, previous_reference, new_reference, phase, opened_at
                FROM sp_security_mqtt_rotation WHERE username = :username
            """), {"username": username}).mappings().first()
        return dict(row) if row else None

    def insert(self, username: str, previous: str, new: str) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO sp_security_mqtt_rotation
                VALUES (:username, :previous, :new, 'open', :opened)
            """), {
                "username": username, "previous": previous, "new": new,
                "opened": datetime.now(UTC).isoformat(),
            })

    def mark_installed(self, username: str) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                UPDATE sp_security_mqtt_rotation SET phase = 'installed' WHERE username = :username
            """), {"username": username})

    def delete(self, username: str) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                DELETE FROM sp_security_mqtt_rotation WHERE username = :username
            """), {"username": username})

    def rows(self) -> list[dict]:
        with self.engine.connect() as db:
            found = db.execute(text("""
                SELECT username, previous_reference, new_reference, phase, opened_at
                FROM sp_security_mqtt_rotation ORDER BY username
            """)).mappings()
            return [dict(row) for row in found]


def _client_body(response: dict) -> dict | None:
    data = response.get("data")
    if not isinstance(data, dict):
        return None
    client = data.get("client")
    return client if isinstance(client, dict) else None


def installed_reference(response: dict) -> str | None:
    if response.get("error") == "Client not found":
        return ""
    client = _client_body(response)
    if client is None or response.get("error"):
        return None
    text_value = client.get("textdescription")
    return text_value if isinstance(text_value, str) else ""


def connection_count(client: dict) -> int | None:
    connections = client.get("connections")
    if isinstance(connections, list):
        return min(len(connections), 255)
    if isinstance(connections, int) and connections >= 0:
        return min(connections, 255)
    return None


class BrokerTelemetry:
    def __init__(
        self,
        directory: Path,
        collector: UsageCollector,
        engine: Engine,
        sender_uid: int,
        *,
        credential_for: CredentialFor,
        username_for: UsernameFor,
        list_clients: ListClients | None = None,
    ):
        self.directory = directory
        self.collector = collector
        self.sender_uid = sender_uid
        self.credential_for = credential_for
        self.username_for = username_for
        self.list_clients = list_clients
        self.rotations = RotationStore(engine)
        self.snapshot: Snapshot | None = None
        self.key = b""
        self.socket_path = directory / "telemetry.sock"
        self.full_table = 0
        self.rejected = 0
        self.unattributed = 0
        self.plugin_unattributed = 0
        self.excluded = 0
        self.plugin_excluded = 0
        self.instance_id = ""
        self.last_beacon: datetime | None = None
        self.beacon_drops = 0
        self.beacon_sequence = 0
        self.partial = False
        self._seen: dict[bytes, deque[int]] = {}
        self._last_sequence: dict[bytes, int] = {}
        self._clients: dict[str, dict] = {}
        self._sessions: dict[str, bool] = {}
        self.cache_state = "unknown"
        self._have_complete = False
        self._last_refresh = 0.0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def covers(self, credential_id: str) -> bool:
        return self.username_for(credential_id) is not None

    def _grant_broker_group(self, path: Path) -> None:
        """Give the configured broker uid group access. A non-root host keeps the owner."""
        try:
            os.chown(path, -1, self.sender_uid)
        except OSError:
            return

    def start(self) -> None:
        self.directory.mkdir(mode=0o750, parents=True, exist_ok=True)
        self._grant_broker_group(self.directory)
        key_path = self.directory / "telemetry.key"
        if not key_path.exists():
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            try:
                os.write(fd, os.urandom(32))
            finally:
                os.close(fd)
        os.chmod(key_path, 0o640)
        self._grant_broker_group(key_path)
        self.key = key_path.read_bytes()
        self.rotations.migrate()
        self.snapshot = Snapshot(self.directory / "telemetry.map")
        self._grant_broker_group(self.snapshot.path)
        if self.socket_path.exists():
            self.socket_path.unlink()
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="sp-mqtt-telemetry", daemon=True)
        self._thread.start()
        if not self._ready.wait(2):
            raise OSError("MQTT telemetry socket did not become ready")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self.snapshot is not None:
            self.snapshot.close()
        try:
            if self.socket_path.exists():
                self.socket_path.unlink()
        except OSError:
            return

    def publish(self, username: str, reference: str, state: int) -> None:
        if self.snapshot is None or not self.snapshot.publish(username, reference, state):
            self.full_table += 1

    def exclude(self, usernames: tuple[str, ...]) -> None:
        """Publish an explicit, bounded set of identities that are not credentials.

        A username that already has a stable or rotating slot is left unchanged.
        An identity that is not in this set stays unattributed.
        """
        if len(usernames) > EXCLUDED_LIMIT:
            raise RuntimeError("too many excluded MQTT identities")
        if self.snapshot is None:
            return
        seen: set[str] = set()
        for username in usernames:
            if not username or username in seen or len(username.encode()) > USERNAME_LEN:
                continue
            seen.add(username)
            state, _reference = self.snapshot.read(username)
            if state in {STATE_STABLE, STATE_ROTATING}:
                continue
            self.publish(username, "", STATE_EXCLUDED)

    def prepare_client(self, command: Command, *, username: str, new_reference: str) -> dict:
        """Reserve a credential change durably before the host obtains its write lock."""
        if self.rotations.get(username) is not None:
            raise RuntimeError("a rotation is already open for this username")
        if self.rotations.open_count() >= OPEN_ROTATIONS:
            raise RuntimeError("too many open MQTT rotations")
        current = command({"command": "getClient", "username": username})
        previous = installed_reference(current)
        if previous is None:
            raise RuntimeError("could not inspect the current broker credential")
        try:
            self.rotations.insert(username, previous, new_reference)
        except IntegrityError as exc:
            raise RuntimeError("a rotation is already open for this username") from exc
        self.publish(username, "", STATE_ROTATING)
        return {
            "username": username, "previous_reference": previous, "new_reference": new_reference,
            "create": current.get("error") == "Client not found",
        }

    def apply_prepared_client(
        self, command: Command, *, intent: dict, password: str, roles: list[dict[str, Any]],
    ) -> str:
        """Change the broker while the host transaction is open, without writing the journal."""
        username = intent["username"]
        previous = intent["previous_reference"]
        new_reference = intent["new_reference"]
        command({
            "command": "createClient" if intent["create"] else "modifyClient",
            "username": username,
            "password": password,
            "textdescription": new_reference,
            "roles": roles,
        })
        installed = installed_reference(command({"command": "getClient", "username": username}))
        if installed == new_reference:
            return "installed"
        return "unchanged" if installed == previous else "unknown"

    def resolve_prepared_client(self, command: Command, username: str, committed_reference: str | None) -> bool:
        """Reconcile intent, host commit, and broker after the host releases its lock.

        An uncommitted password cannot be rolled back because it is never stored.
        Revoke that broker client so the original bootstrap or recovery flow can
        issue another credential. Leave an unverifiable intent open.
        """
        row = self.rotations.get(username)
        if row is None:
            return True
        installed = installed_reference(command({"command": "getClient", "username": username}))
        previous = row["previous_reference"]
        target = row["new_reference"]
        if installed is None:
            return False
        if installed == target and committed_reference == target:
            self.rotations.mark_installed(username)
            self.finish(username)
            return True
        if installed == target:
            command({"command": "deleteClient", "username": username})
            read_back = command({"command": "getClient", "username": username})
            if read_back.get("error") != "Client not found":
                return False
            installed = ""
        elif installed not in ("", previous):
            return False
        tracked = installed if installed == committed_reference else ""
        self.publish(username, tracked, STATE_STABLE if tracked else STATE_EMPTY)
        self.rotations.delete(username)
        return True

    def install_client(
        self,
        command: Command,
        *,
        username: str,
        password: str,
        roles: list[dict[str, Any]],
        new_reference: str,
    ) -> str:
        """Install when no separate host transaction is active."""
        intent = self.prepare_client(command, username=username, new_reference=new_reference)
        outcome = self.apply_prepared_client(command, intent=intent, password=password, roles=roles)
        if outcome == "installed":
            self.rotations.mark_installed(username)
        elif outcome == "unchanged":
            self.resolve_prepared_client(command, username, intent["previous_reference"])
        return outcome

    def finish(self, username: str) -> None:
        row = self.rotations.get(username)
        if row is None or row["phase"] != "installed":
            return
        self.publish(username, row["new_reference"], STATE_STABLE)
        self.rotations.delete(username)

    def recover(self, command: Command, committed_reference=None) -> None:
        for row in self.rotations.rows():
            if committed_reference is not None:
                self.publish(row["username"], "", STATE_ROTATING)
                self.resolve_prepared_client(command, row["username"], committed_reference(row["username"]))
                continue
            installed = installed_reference(command({"command": "getClient", "username": row["username"]}))
            if installed is None:
                self.publish(row["username"], "", STATE_ROTATING)
                continue
            if installed == row["new_reference"]:
                self.rotations.mark_installed(row["username"])
                continue
            self.rotations.delete(row["username"])
            self.publish(
                row["username"], row["previous_reference"],
                STATE_STABLE if row["previous_reference"] else STATE_EMPTY,
            )

    def broker_tracking(self) -> str:
        if self.last_beacon is None or datetime.now(UTC) - self.last_beacon > BEACON_GAP:
            return "unavailable"
        if self.partial:
            return "partial"
        return "available"

    def overview(self) -> dict:
        return {
            "broker_tracking": self.broker_tracking(),
            "broker_instance_id": self.instance_id or None,
            "broker_last_beacon_at": self.last_beacon.isoformat() if self.last_beacon else None,
            "broker_dropped_connects": self.beacon_drops,
            "broker_unattributed_connects": max(self.unattributed, self.plugin_unattributed),
            "broker_excluded_connects": max(self.excluded, self.plugin_excluded),
            "broker_cache": self.cache_state,
        }

    def detail(self, credential_id: str) -> dict:
        username = self.username_for(credential_id)
        tracking = "available" if self.broker_tracking() == "available" else "unavailable"
        if not username or self.cache_state != "current":
            return {
                "broker_status": "unknown",
                "session_state": "unknown",
                "tracking": tracking,
            }
        client = self._clients.get(username)
        if client is None:
            return {"broker_status": "missing", "session_state": "unknown", "tracking": tracking}
        status = "disabled" if client.get("disabled") else "enabled"
        session = self._sessions.get(username)
        if session is None:
            count = client.get("connections")
            session_state = "unknown" if count is None else ("connected" if count else "disconnected")
        else:
            session_state = "connected" if session else "disconnected"
        return {"broker_status": status, "session_state": session_state, "tracking": tracking}

    def refresh_cache(self, now: float | None = None) -> None:
        import time

        moment = time.monotonic() if now is None else now
        if self.list_clients is None:
            return
        if self._have_complete and moment - self._last_refresh < 30:
            return
        try:
            payload = self.list_clients()
            encoded = json.dumps(payload).encode()
        except (OSError, TypeError, ValueError):
            self.cache_state = "stale" if self._have_complete else "unknown"
            self._sessions.clear()
            return
        clients = payload.get("clients") if isinstance(payload, dict) else None
        total = payload.get("totalCount") if isinstance(payload, dict) else None
        if (
            not isinstance(clients, list)
            or len(encoded) > MAX_LIST_BYTES
            or len(clients) > MAX_CLIENTS
            or (isinstance(total, int) and (total > MAX_CLIENTS or total != len(clients)))
        ):
            self.cache_state = "incomplete" if self._have_complete else "unknown"
            self._sessions.clear()
            return
        parsed: dict[str, dict] = {}
        for item in clients:
            if not isinstance(item, dict) or not isinstance(item.get("username"), str):
                self.cache_state = "incomplete" if self._have_complete else "unknown"
                self._sessions.clear()
                return
            parsed[item["username"]] = {
                "disabled": bool(item.get("disabled", False)),
                "connections": connection_count(item),
            }
        with self._lock:
            self._clients = parsed
            self._have_complete = True
            self.cache_state = "current"
            self._last_refresh = moment

    def _note_session(self, username: str, connected: bool) -> None:
        if self.cache_state != "current" or not username:
            return
        self._sessions[username] = connected

    def _accept_sequence(self, instance: bytes, sequence: int) -> str:
        seen = self._seen.setdefault(instance, deque(maxlen=REPLAY_LIMIT))
        if sequence in seen:
            return "replay"
        previous = self._last_sequence.get(instance)
        gap = previous is not None and sequence > previous + 1
        self._last_sequence[instance] = sequence
        seen.append(sequence)
        return "gap" if gap else "ok"

    def receive_packet(self, packet: bytes, uid: int | None) -> None:
        if uid != self.sender_uid:
            self.rejected += 1
            return
        fields = open_datagram(self.key, packet)
        if fields is None:
            self.rejected += 1
            return
        (
            version, kind, instance, sequence, occurred_ms, user_len, username, addr_len, address,
            _port, ref_len, reference, _flags, seen, sent, dropped, unattributed, beacons_sent,
            _beacons_dropped, _invalid, excluded,
        ) = fields
        del seen, sent, beacons_sent
        if version != 1 or kind not in {KIND_CONNECT, KIND_DENIAL, KIND_BEACON, KIND_SESSION}:
            self.rejected += 1
            return
        sequence_state = self._accept_sequence(instance, sequence)
        if sequence_state == "replay":
            self.rejected += 1
            return
        name = _text(username)[:user_len]
        peer = canonical_address(_text(address)[:addr_len])
        ref = _text(reference)[:ref_len]
        occurred = datetime.fromtimestamp(occurred_ms / 1000, UTC)
        if kind == KIND_BEACON:
            changed = bool(self.instance_id and self.instance_id != instance.hex())
            grew = dropped > self.beacon_drops or unattributed > self.plugin_unattributed
            self.instance_id = instance.hex()
            self.beacon_drops = dropped
            self.plugin_unattributed = unattributed
            self.plugin_excluded = excluded
            self.beacon_sequence = sequence
            self.last_beacon = datetime.now(UTC)
            self.partial = changed or grew or sequence_state == "gap"
            self.refresh_cache()
            return
        checked = reference_for(name, ref) if kind == KIND_CONNECT else ref
        if kind == KIND_CONNECT and checked is None:
            self.rejected += 1
            return
        if kind == KIND_SESSION:
            self._note_session(name, False)
            return
        if kind == KIND_DENIAL:
            self._note_session(name, False)
            self.collector.submit(Failure(
                401, occurred, "mqtt", "mqtt-password", "operation.other",
                "credential_missing" if not name else None,
                peer, None, None, self.collector.service_id, bool(not name),
            ))
            return
        self._note_session(name, True)
        if checked == EXCLUDED:
            state, _slot_reference = self.snapshot.read(name) if self.snapshot is not None else (STATE_EMPTY, "")
            if state != STATE_EXCLUDED:
                self.unattributed += 1
                self.partial = True
                return
            self.excluded += 1
            return
        if checked == UNATTRIBUTED:
            self.unattributed += 1
            self.partial = True
            return
        credential_id = self.credential_for(name, checked)
        if credential_id is None:
            self.unattributed += 1
            self.partial = True
            return
        self.collector.submit(Use(credential_id, peer, None, None, occurred))

    def _serve(self) -> None:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        server.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o660)
        self._grant_broker_group(self.socket_path)
        server.settimeout(0.2)
        self._ready.set()
        try:
            while not self._stop.is_set():
                try:
                    packet, ancdata, flags, _address = server.recvmsg(32 + PAYLOAD.size, 256)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    self.rejected += 1
                    continue
                uid = None
                for level, kind, data in ancdata:
                    if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and len(data) >= 12:
                        _pid, uid, _gid = struct.unpack("iII", data[:12])
                self.receive_packet(packet, uid)
        finally:
            server.close()
