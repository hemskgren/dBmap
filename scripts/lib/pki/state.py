"""Explicit offline workspace, serialized snapshots and signed audit exports."""

import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .profiles import now

REPO = Path(__file__).resolve().parents[3]
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
FILE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
MAX_BACKUP = 64 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def read_json(path):
    return json.loads(path.read_bytes())


def run(*args, cwd=None, data=None, output=subprocess.PIPE):
    # Avoid ambient OpenSSL configuration and keep raw subprocess errors out of audit/output.
    env = {"PATH": os.defpath, "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"}
    result = subprocess.run(
        args, cwd=cwd, input=data if data is not None else b"", stdout=output,
        stderr=subprocess.DEVNULL, env=env, check=False,
    )
    if result.returncode:
        raise ValueError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout


def identifier(value):
    if not ID.fullmatch(value):
        raise ValueError("Invalid environment, operator or CA identifier")
    return value


def private_workspace(path):
    path = path.absolute()
    if path.resolve() != path or path.is_relative_to(REPO) or REPO.is_relative_to(path):
        raise ValueError("Use a canonical workspace outside the repository")
    return path


def require_private_directory(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Workspace and CA state must be owner-only directories")


def safe_files(directory):
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if not all(FILE.fullmatch(part) for part in relative.parts):
            raise ValueError("Unexpected path in CA state")
        info = path.stat(follow_symlinks=False)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("CA state must be owner-only")
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("CA state contains a link or unsupported file")
        yield relative, path


def metadata(snapshot):
    return read_json(snapshot / "state.json")


def current(workspace):
    fd = os.open(workspace / "current", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Invalid CA state pointer")
        revision = handle.read(64).decode().strip()
    if not re.fullmatch(r"[a-f0-9]{32}", revision):
        raise ValueError("Invalid CA state revision")
    snapshot = workspace / revision
    require_private_directory(snapshot)
    list(safe_files(snapshot))
    return snapshot


@contextmanager
def locked(workspace, exclusive):
    require_private_directory(workspace)
    fd = os.open(workspace, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def commit(workspace, stage):
    for _, path in safe_files(stage):
        sync(path)
    for path in sorted(stage.rglob("*"), reverse=True):
        if path.is_dir():
            sync(path)
    sync(stage)
    revision = uuid.uuid4().hex
    stage.rename(workspace / revision)
    sync(workspace)
    pointer = workspace / f"pointer-{revision}"
    pointer.write_text(revision + "\n")
    sync(pointer)
    pointer.replace(workspace / "current")
    sync(workspace)
    for old in workspace.iterdir():
        if old.name != revision and re.fullmatch(r"[a-f0-9]{32}", old.name):
            shutil.rmtree(old)


@contextmanager
def transaction(workspace, source=None):
    with tempfile.TemporaryDirectory(prefix="transaction-", dir=workspace) as temp:
        stage = Path(temp)
        if source is not None:
            shutil.copytree(source, stage, dirs_exist_ok=True)
        yield stage
        commit(workspace, stage)


def audit_head(snapshot):
    head = None
    sequence = 0
    for line in (snapshot / "audit.jsonl").read_bytes().splitlines():
        event = json.loads(line)
        if event["previous_sha256"] != head or event["sequence"] != sequence + 1:
            raise ValueError("Invalid audit journal sequence or hash chain")
        head = digest(encode(event))
        sequence += 1
    return sequence, head


def audit(snapshot, args, outcome, details=None):
    sequence, head = audit_head(snapshot)
    event = {
        "schema_version": 1, "event_id": uuid.uuid4().hex,
        "occurred_at": now().isoformat(), "clock_status": "operator-managed",
        "sequence": sequence + 1, "previous_sha256": head,
        "operation": args.command, "environment": args.environment,
        "mode": args.mode, "principal_id": args.operator, "outcome": outcome,
        "details": details or {},
    }
    with (snapshot / "audit.jsonl").open("ab") as handle:
        handle.write(encode(event))
    return event


def write_new(path, data):
    with path.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())



def replace_json(path, value, *, mode=0o600):
    """Durably replace a JSON file within its containing filesystem."""
    fd, temporary = tempfile.mkstemp(prefix=".pki-", dir=path.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(encode(value))
            handle.flush()
            os.fsync(handle.fileno())
        staged.replace(path)
        sync(path.parent)
    finally:
        staged.unlink(missing_ok=True)


def backup_payload(snapshot):
    files = {str(relative): base64.b64encode(path.read_bytes()).decode()
             for relative, path in safe_files(snapshot)}
    return encode({"version": 1, "files": files})


def unpack(payload, directory):
    if len(payload) > MAX_BACKUP:
        raise ValueError("Backup exceeds supported size")
    document = json.loads(payload)
    if document["version"] != 1:
        raise ValueError("Unsupported backup version")
    for name, content in document["files"].items():
        if not all(FILE.fullmatch(part) for part in name.split("/")):
            raise ValueError("Unsafe path in backup")
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        write_new(path, base64.b64decode(content, validate=True))
