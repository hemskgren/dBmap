"""Linux removable storage guard for production signing."""

import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from . import state


def registry(path, *, qualification=False):
    if path is None:
        raise ValueError("Production requires --storage with an approved storage registry")
    path = path.absolute()
    if path.resolve() != path or any(
        item.stat().st_uid != 0 or item.stat().st_mode & 0o022 for item in (path, *path.parents)
    ) or not path.is_file():
        raise ValueError("Storage registry and its parent directories must be root-owned and protected")
    entry = state.read_json(path)
    for field in ("environment", "ca", "mapper"):
        state.identifier(entry[field])
    for field in ("luks_uuid", "filesystem_uuid", "partition_uuid"):
        if not re.fullmatch(r"[a-fA-F0-9-]{8,64}", entry[field]):
            raise ValueError(f"Invalid storage registry {field}")
    access = "qualification" if qualification else "active"
    if entry["role"] not in {"root", "ica"} or entry["access"] != access:
        raise ValueError("This device is not authorized as the active signer")
    if not re.fullmatch(r"[a-zA-Z0-9._:+-]+", entry["device_id"]):
        raise ValueError("Invalid physical device by-id")
    if qualification and (not entry["environment"].startswith("lab-ops-")
                          or not entry["device_id"].startswith("usb-")
                          or not re.fullmatch(r"dbmap-lab-[a-z0-9]{1,6}", entry["label"])):
        raise ValueError("Qualification requires an isolated lab-ops environment and dedicated USB label")
    mount = Path(entry["mount"])
    if not mount.is_absolute() or mount.resolve() != mount:
        raise ValueError("Storage mount must be canonical")
    for field in ("fingerprint", "audit_key_sha256"):
        if field in entry and not re.fullmatch(r"[0-9a-f]{64}", entry[field]):
            raise ValueError(f"Invalid storage registry {field}")
    return entry


def offline():
    for flags in Path("/sys/class/net").glob("*/flags"):
        if flags.parent.name != "lo" and int(flags.read_text(), 16) & 1:
            raise ValueError("Root CA operations require all non-loopback network interfaces down")


def device_number(path):
    info = path.stat()
    if not stat.S_ISBLK(info.st_mode):
        raise ValueError(f"Expected a block device at {path}")
    return f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"


def devices(entry):
    mapper = Path("/dev/mapper") / entry["mapper"]
    partition = Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
    if not mapper.exists():
        raise ValueError("Expected encrypted mapper is locked or missing")
    if device_number(Path("/dev/disk/by-id") / entry["device_id"]) != device_number(partition):
        raise ValueError("Incorrect physical device identity")
    mapped = device_number(mapper)
    sysdev = Path("/sys/dev/block") / mapped
    uuid = (sysdev / "dm" / "uuid").read_text().strip()
    if uuid != f"CRYPT-LUKS2-{entry['luks_uuid'].replace('-', '').lower()}-{entry['mapper']}":
        raise ValueError("Incorrect LUKS2 mapper identity")
    slaves = list((sysdev / "slaves").iterdir())
    if len(slaves) != 1 or (slaves[0] / "dev").read_text().strip() != device_number(partition):
        raise ValueError("Incorrect physical partition for the encrypted mapper")
    filesystem = Path("/dev/disk/by-uuid") / entry["filesystem_uuid"]
    if device_number(filesystem) != mapped:
        raise ValueError("Incorrect encrypted filesystem identity")
    if entry["access"] == "qualification":
        label = Path("/dev/disk/by-label") / entry["label"]
        if device_number(label) != mapped:
            raise ValueError("Qualification filesystem does not have the approved Lab label")
    return mapper, partition, mapped


def mounts():
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields, detail = line.split(" - ", 1)
        mount_id, _, number, root, target, flags, *_ = fields.split()
        yield mount_id, number, root, Path(target), set(flags.split(",")), detail.split()[0]


def fd_mount_id(fd):
    return next(line.split()[1] for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
                if line.startswith("mnt_id:"))


@contextmanager
def transfer_mount(mount, destination):
    if not mount.is_absolute() or mount.resolve() != mount or not destination.is_relative_to(mount):
        raise ValueError("Destination must be inside the explicitly selected backup mount")
    fd = os.open(mount, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        entries = [item for item in mounts() if item[3] == mount]
        if len(entries) != 1 or entries[0][0] != fd_mount_id(fd):
            raise ValueError("External backup store is not mounted at the selected path")
        if "rw" not in entries[0][4] or destination.parent.stat().st_dev != os.fstat(fd).st_dev:
            raise ValueError("External backup destination is not on the selected writable mount")
        yield
    finally:
        os.close(fd)


@contextmanager
def guarded(entry, workspace):
    mount = Path(entry["mount"])
    if workspace != mount / entry["ca"]:
        raise ValueError("Workspace does not match the approved mount and CA")
    if entry["role"] == "root":
        offline()
    _, _, mapped = devices(entry)
    fd = os.open(mount, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mount_id = fd_mount_id(fd)
        entries = [item for item in mounts() if item[3] == mount]
        if len(entries) != 1:
            raise ValueError("Expected encrypted volume is not mounted at its approved path")
        actual_id, number, root, _, flags, filesystem = entries[0]
        if (actual_id != mount_id or number != mapped or root != "/" or filesystem != "ext4"
                or not {"rw", "nodev", "nosuid", "noexec"} <= flags):
            raise ValueError("Incorrect encrypted mount source, type or options")
        if workspace.exists() and os.stat(workspace).st_dev != os.fstat(fd).st_dev:
            raise ValueError("CA workspace is on an unexpected filesystem")
        if any(path.is_relative_to(workspace) for _, _, _, path, _, _ in mounts()):
            raise ValueError("Nested mounts are not allowed in CA state")
        yield
    finally:
        os.close(fd)


def lock(entry):
    """Unmount only the verified mapper and confirm it is closed."""
    mount = Path(entry["mount"])
    mapper = Path("/dev/mapper") / entry["mapper"]
    if mapper.exists():
        mapper, partition, mapped = devices(entry)
        locations = [path for _, number, _, path, _, _ in mounts() if number == mapped]
        if locations:
            if locations != [mount]:
                raise ValueError("Encrypted mapper has unexpected mounts")
            state.run("udisksctl", "unmount", "--block-device", str(mapper), "--no-user-interaction")
        if any(number == mapped or path == mount for _, number, _, path, _, _ in mounts()):
            raise ValueError("ICA mount is still present")
        state.run("udisksctl", "lock", "--block-device", str(partition), "--no-user-interaction")
    if mapper.exists() or any(path == mount for _, _, _, path, _, _ in mounts()):
        raise ValueError("ICA storage is not locked")
