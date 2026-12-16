"""Fail-closed enrollment of previously missing storage-registry identity pins."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from . import state, storage
from .profiles import now

PIN_FIELDS = ("fingerprint", "audit_key_sha256")
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")


def inspect(path, pins, *, qualification):
    entry = storage.registry(path, qualification=qualification)
    if not isinstance(pins, dict) or set(pins) != set(PIN_FIELDS):
        raise ValueError(
            "Both witnessed certificate and audit-key SHA-256 identities are required"
        )
    for field, value in pins.items():
        if not isinstance(value, str) or not HEX_SHA256.fullmatch(value):
            raise ValueError(f"Invalid witnessed {field}")
        if field in entry and entry[field] != value:
            raise ValueError(
                f"Existing {field} conflicts with the witnessed identity; pin replacement is not supported"
            )
    missing = [field for field in PIN_FIELDS if field not in entry]
    return entry, missing


def _read_fd(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _replace(path, fd, before, value):
    original = os.fstat(fd)
    xattrs = [(name, os.getxattr(fd, name)) for name in os.listxattr(fd)]
    temporary_fd, temporary_name = tempfile.mkstemp(
        prefix=".pki-registry-", dir=path.parent
    )
    staged = Path(temporary_name)
    try:
        os.fchown(temporary_fd, original.st_uid, original.st_gid)
        os.fchmod(temporary_fd, stat.S_IMODE(original.st_mode))
        for name, content in xattrs:
            os.setxattr(temporary_fd, name, content)
        payload = state.encode(value)
        with os.fdopen(temporary_fd, "wb", closefd=True) as handle:
            temporary_fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

        current = os.stat(path, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
            raise ValueError("Registry changed concurrently; no pins were enrolled")
        verify_fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if (
                hashlib.sha256(_read_fd(verify_fd)).hexdigest()
                != hashlib.sha256(before).hexdigest()
            ):
                raise ValueError("Registry changed concurrently; no pins were enrolled")
        finally:
            os.close(verify_fd)

        os.replace(staged, path)
        state.sync(path.parent)
    finally:
        if temporary_fd >= 0:
            os.close(temporary_fd)
        staged.unlink(missing_ok=True)


def enroll(path, pins, *, expected_sha256, operator, qualification):
    path = Path(path).absolute()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("Invalid expected registry digest")
    entry, missing = inspect(path, pins, qualification=qualification)
    if not missing:
        return {"status": "already-matches", "registry": entry}
    if os.geteuid() != 0:
        raise ValueError("A custodian must run registry pin enrollment with sudo")
    operator = state.identifier(operator)

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Storage registry must be a regular file")
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = _read_fd(fd)
        current_digest = hashlib.sha256(before).hexdigest()
        if current_digest != expected_sha256:
            raise ValueError(
                "Registry changed since it was inspected; rerun the read-only qualification preflight"
            )
        current = json.loads(before)
        checked = storage.registry(path, qualification=qualification)
        if checked != current:
            raise ValueError("Registry changed while it was being checked")
        entry, missing = inspect(path, pins, qualification=qualification)
        if not missing:
            return {"status": "already-matches", "registry": entry}

        updated = dict(entry)
        for field in missing:
            updated[field] = pins[field]
        history = updated.get("pin_enrollment_history", [])
        if not isinstance(history, list):
            raise TypeError("Invalid registry pin enrollment history")
        history = list(history)
        history.append(
            {
                "timestamp": now().isoformat(),
                "operator": state.identifier(operator),
                "role": entry["role"],
                "environment": entry["environment"],
                "ca": entry["ca"],
                "registry_sha256_before": current_digest,
                "enrolled": {field: pins[field] for field in missing},
            }
        )
        updated["pin_enrollment_history"] = history
        _replace(path, fd, before, updated)
        return {"status": "enrolled", "registry": updated}
    finally:
        os.close(fd)
