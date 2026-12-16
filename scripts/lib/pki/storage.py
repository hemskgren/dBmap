"""Linux removable storage guard for production signing."""

import json
import os
import re
import shlex
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from . import state


def credential_reference(value):
    """A public locator, never an unlock credential or password hint."""
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:vault|custody):[A-Za-z0-9][A-Za-z0-9 ._/-]{0,79}", value
    ):
        raise ValueError(
            "Use a non-secret reference such as vault:Lab Root or custody:LAB-042"
        )
    return value


def credential_guidance(role, environment, reference=None):
    purpose = (
        "offline Root CA ceremony"
        if role == "root"
        else "ICA qualification or recovery sessions"
    )
    reference = (
        credential_reference(reference)
        if reference is not None
        else "use your independent custody record"
    )
    return (
        f"{environment} | {role.upper()} volume | {purpose}\n"
        f"{role.upper()} LUKS2 volume\n"
        f"Credential reference: {reference}\n"
        "Next prompt: UDisks volume passphrase, not workstation sudo or encrypted-backup credentials."
    )


def registry(path, *, qualification=False):
    if path is None:
        raise ValueError(
            "Production requires --storage with an approved storage registry"
        )
    path = path.absolute()
    if (
        path.resolve() != path
        or any(
            item.stat().st_uid != 0 or item.stat().st_mode & 0o022
            for item in (path, *path.parents)
        )
        or not path.is_file()
    ):
        raise ValueError(
            "Storage registry and its parent directories must be root-owned and protected"
        )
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
    if qualification and (
        not entry["environment"].startswith("lab-ops-")
        or not entry["device_id"].startswith("usb-")
        or not re.fullmatch(r"dbmap-lab-[a-z0-9]{1,6}", entry["label"])
    ):
        raise ValueError(
            "Qualification requires an isolated lab-ops environment and dedicated USB label"
        )
    mount = Path(entry["mount"])
    if not mount.is_absolute() or mount.resolve() != mount:
        raise ValueError("Storage mount must be canonical")
    for field in ("fingerprint", "audit_key_sha256"):
        if field in entry and not re.fullmatch(r"[0-9a-f]{64}", entry[field]):
            raise ValueError(f"Invalid storage registry {field}")
    if "credential_ref" in entry:
        credential_reference(entry["credential_ref"])
    return entry


def offline():
    for flags in Path("/sys/class/net").glob("*/flags"):
        if flags.parent.name != "lo" and int(flags.read_text(), 16) & 1:
            raise ValueError(
                "Root CA operations require all non-loopback network interfaces down"
            )


def device_number(path):
    info = path.stat()
    if not stat.S_ISBLK(info.st_mode):
        raise ValueError(f"Expected a block device at {path}")
    return f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"


def check_mapping(mapper, partition, luks_uuid):
    mapped = device_number(mapper)
    sysdev = Path("/sys/dev/block") / mapped
    uuid = (sysdev / "dm" / "uuid").read_text().strip()
    if uuid != f"CRYPT-LUKS2-{luks_uuid.replace('-', '').lower()}-{mapper.name}":
        raise ValueError("Incorrect LUKS2 mapper identity")
    slaves = list((sysdev / "slaves").iterdir())
    if len(slaves) != 1 or (slaves[0] / "dev").read_text().strip() != device_number(
        partition
    ):
        raise ValueError("Incorrect physical partition for the encrypted mapper")
    return mapped


def approved_partition(entry):
    partition = Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
    if device_number(Path("/dev/disk/by-id") / entry["device_id"]) != device_number(
        partition
    ):
        raise ValueError("Incorrect physical device identity")
    return partition


def devices(entry):
    mapper = Path("/dev/mapper") / entry["mapper"]
    if not mapper.exists():
        raise ValueError("Expected encrypted mapper is locked or missing")
    partition = approved_partition(entry)
    mapped = check_mapping(mapper, partition, entry["luks_uuid"])
    filesystem = Path("/dev/disk/by-uuid") / entry["filesystem_uuid"]
    if device_number(filesystem) != mapped:
        raise ValueError("Incorrect encrypted filesystem identity")
    if entry["access"] == "qualification":
        label = Path("/dev/disk/by-label") / entry["label"]
        if device_number(label) != mapped:
            raise ValueError(
                "Qualification filesystem does not have the approved Lab label"
            )
    return mapper, partition, mapped


def mounts():
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields, detail = line.split(" - ", 1)
        mount_id, _, number, root, target, flags, *_ = fields.split()
        yield (
            mount_id,
            number,
            root,
            Path(target),
            set(flags.split(",")),
            detail.split()[0],
        )


def fd_mount_id(fd):
    return next(
        line.split()[1]
        for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
        if line.startswith("mnt_id:")
    )


@contextmanager
def transfer_mount(mount, destination):
    if (
        not mount.is_absolute()
        or mount.resolve() != mount
        or not destination.is_relative_to(mount)
    ):
        raise ValueError(
            "Destination must be inside the explicitly selected backup mount"
        )
    fd = os.open(mount, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        entries = [item for item in mounts() if item[3] == mount]
        if len(entries) != 1 or entries[0][0] != fd_mount_id(fd):
            raise ValueError(
                "External backup store is not mounted at the selected path"
            )
        if (
            "rw" not in entries[0][4]
            or destination.parent.stat().st_dev != os.fstat(fd).st_dev
        ):
            raise ValueError(
                "External backup destination is not on the selected writable mount"
            )
        yield
    finally:
        os.close(fd)


@contextmanager
def _verified_mount(entry):
    mount = Path(entry["mount"])
    _, _, mapped = devices(entry)
    fd = os.open(mount, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mount_id = fd_mount_id(fd)
        entries = [item for item in mounts() if item[3] == mount]
        if len(entries) != 1:
            raise ValueError(
                "Expected encrypted volume is not mounted at its approved path"
            )
        actual_id, number, root, _, flags, filesystem = entries[0]
        if (
            actual_id != mount_id
            or number != mapped
            or root != "/"
            or filesystem != "ext4"
            or not {"rw", "nodev", "nosuid", "noexec"} <= flags
        ):
            raise ValueError("Incorrect encrypted mount source, type or options")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def guarded(entry, workspace):
    if workspace != Path(entry["mount"]) / entry["ca"]:
        raise ValueError("Workspace does not match the approved mount and CA")
    if entry["role"] == "root":
        offline()
    with _verified_mount(entry) as fd:
        if workspace.exists() and os.stat(workspace).st_dev != os.fstat(fd).st_dev:
            raise ValueError("CA workspace is on an unexpected filesystem")
        if any(path.is_relative_to(workspace) for _, _, _, path, _, _ in mounts()):
            raise ValueError("Nested mounts are not allowed in CA state")
        yield


def prepare_empty_lab_mount(entry, uid, gid):
    """Set ownership of a verified empty Lab filesystem without opening any CA state."""
    if (
        entry["access"] != "qualification"
        or not entry["environment"].startswith("lab-ops-")
        or not re.fullmatch(r"dbmap-lab-[a-z0-9]{1,6}", entry["label"])
        or uid <= 0
    ):
        raise ValueError(
            "Only an empty qualification filesystem for a non-root operator can be prepared"
        )
    mount = Path(entry["mount"])
    with _verified_mount(entry) as fd:
        if any(
            path != mount and path.is_relative_to(mount)
            for _, _, _, path, _, _ in mounts()
        ):
            raise ValueError(
                "Nested mounts are not allowed during empty Lab preparation"
            )
        entries = set(os.listdir(fd))
        if entries - {"lost+found"}:
            raise ValueError("Lab preparation requires an empty filesystem")
        if "lost+found" in entries:
            recovery = os.open("lost+found", os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                if os.listdir(recovery):
                    raise ValueError(
                        "Lab preparation requires an empty lost+found directory"
                    )
            finally:
                os.close(recovery)
        os.fchown(fd, uid, gid)
        os.fchmod(fd, 0o700)
        os.fsync(fd)


def mount_command(mapper, mount):
    return [
        "sudo",
        "mount",
        "-t",
        "ext4",
        "-o",
        "rw,nodev,nosuid,noexec",
        str(mapper),
        str(mount),
    ]


def lifecycle_command(*command, remediation):
    # Keep terminal authentication available to sudo and retain diagnostic stderr.
    result = subprocess.run(
        command, stdout=sys.stderr, stderr=subprocess.PIPE, text=True, check=False
    )
    if result.returncode:
        diagnostic = result.stderr.strip()
        detail = f" ({diagnostic})" if diagnostic else ""
        raise ValueError(
            f"{shlex.join(command)} failed (exit {result.returncode}){detail}. {remediation}"
        )
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")


def require_locked(entry):
    device_id = entry.get("device_id")
    if not isinstance(device_id, str) or not re.fullmatch(
        r"[a-zA-Z0-9._:+-]+", device_id
    ):
        raise ValueError("A valid registered physical device by-id is required")
    mount = Path(entry["mount"])
    mapper = Path("/dev/mapper") / entry["mapper"]
    if mapper.exists() or any(
        path == mount or path.is_relative_to(mount) for _, _, _, path, _, _ in mounts()
    ):
        raise ValueError(
            f"{entry['role'].upper()} storage is still mounted or unlocked at {mount}"
        )
    partition = Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
    alias = Path("/dev/disk/by-id") / device_id
    if partition.exists() or alias.exists():
        number = device_number(approved_partition(entry))
        if any((Path("/sys/dev/block") / number / "holders").iterdir()):
            raise ValueError(
                "The registered partition is still held by another block mapping"
            )


def lock(entry, *, non_interactive=False):
    """Use normal privileged unmount for a privileged mount, then lock via UDisks."""
    mount = Path(entry["mount"])
    mapper = Path("/dev/mapper") / entry["mapper"]
    if mapper.exists():
        mapper, partition, mapped = devices(entry)
        locations = [path for _, number, _, path, _, _ in mounts() if number == mapped]
        if locations:
            if locations != [mount] or any(
                path != mount and path.is_relative_to(mount)
                for _, _, _, path, _, _ in mounts()
            ):
                raise ValueError(
                    "Encrypted mapper has unexpected or nested mounts; inspect findmnt before retrying"
                )
            with _verified_mount(entry):
                pass
            sudo = ["sudo", "-n"] if non_interactive else ["sudo"]
            if not non_interactive:
                print(
                    f"Unmount {mount}. If sudo prompts, use your workstation sudo credential.",
                    file=sys.stderr,
                    flush=True,
                )
            lifecycle_command(
                *sudo,
                "umount",
                "--",
                str(mount),
                remediation=f"Check sudo authorization and close users of {mount}, then retry normal unmount",
            )
        if any(
            number == mapped or path.is_relative_to(mount)
            for _, number, _, path, _, _ in mounts()
        ):
            raise ValueError(
                "The volume is still mounted; lock was not attempted. Inspect findmnt before retrying"
            )
        lifecycle_command(
            "udisksctl",
            "lock",
            "--block-device",
            str(partition),
            "--no-user-interaction",
            remediation="Check UDisks authorization and the partition's active mappings, then retry lock",
        )
    require_locked(entry)


def usb_inventory(device):
    path = device.absolute()
    if path.parent != Path("/dev/disk/by-id") or not path.name.startswith("usb-"):
        raise ValueError("Select the whole USB disk by its /dev/disk/by-id/usb-* name")
    resolved = path.resolve(strict=True)
    data = json.loads(
        state.run(
            "lsblk",
            "--json",
            "--tree",
            "--paths",
            "--bytes",
            "--output",
            "NAME,PATH,TYPE,TRAN,MODEL,SERIAL,SIZE,RO,MOUNTPOINTS,FSTYPE,LABEL,UUID,PTTYPE,PARTTYPE,PARTLABEL,PARTUUID",
            str(resolved),
        )
    )
    if len(data["blockdevices"]) != 1:
        raise ValueError("Could not identify one whole USB device")
    return {
        "selected_by_id": str(path),
        "resolved_path": str(resolved),
        "device": data["blockdevices"][0],
    }


def check_idle_usb(disk):
    if disk["type"] != "disk" or disk["tran"] != "usb" or not disk["serial"]:
        raise ValueError("Expected a USB disk with a stable serial")
    for item in (disk, *disk.get("children", [])):
        if any(item.get("mountpoints") or []) or (
            item is not disk and (item["type"] != "part" or item.get("children"))
        ):
            raise ValueError(
                "USB disk is in active use or has open device mappings; close them first"
            )
        holders = Path("/sys/class/block") / Path(item["path"]).name / "holders"
        if not holders.is_dir() or any(holders.iterdir()):
            raise ValueError("USB disk or partition has active block-device holders")
