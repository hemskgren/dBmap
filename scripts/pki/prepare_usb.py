#!/usr/bin/env python3
"""Plan or prepare a dedicated disposable PKI Lab USB on Linux."""

import argparse
import getpass
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import uuid
import warnings
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pki_inspect
from lib.pki import state, storage

MINIMUM_BYTES = 640 * 1024**2
REGISTRY_BASE = Path("/etc/sp-pki")
MOUNT_BASE = Path("/mnt/sp-pki-lab")
RECORDS_BASE = Path("/var/lib/sp-pki-lab")
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
TOOLS = {
    # Package, version argument, minimum supported version.
    "lsblk": ("util-linux", "--version", (2, 39)),
    "sfdisk": ("fdisk", "--version", (2, 39)),
    "cryptsetup": ("cryptsetup-bin", "--version", (2, 6)),
    "mkfs.ext4": ("e2fsprogs", "-V", (1, 46)),
    "mount": ("mount", "--version", (2, 39)),
    "umount": ("mount", "--version", (2, 39)),
    "blkid": ("util-linux", "--version", (2, 39)),
    "udevadm": ("udev", "--version", (249,)),
}
SYSTEM_PARTTYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",  # EFI system
    "21686148-6449-6e6f-744e-656564454649",  # BIOS boot
    "0xef", "0xea",
}
PROTECTED_TYPES = {"crypto_luks", "lvm2_member", "linux_raid_member", "zfs_member", "bitlocker", "swap"}


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", type=Path, required=True, help="whole disk /dev/disk/by-id/usb-*")
    parser.add_argument("--environment", required=True, help="new lab-ops-* environment")
    parser.add_argument("--operator", required=True, help="local non-root account that will run qualification")
    for role in ("root", "ica"):
        parser.add_argument(f"--{role}-credential-ref",
                            help="optional non-secret vault: or custody: locator; never pass a password or hint")
    parser.add_argument("--protect-registry", action="append", type=Path, default=[],
                        help="additional production registry outside /etc/sp-pki")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="prepare media after a typed destructive confirmation")
    action.add_argument("--check-apply", action="store_true", help="read-only check of all apply prerequisites")
    parser.add_argument("--json", action="store_true", help="write the final result as JSON")
    parser.add_argument("--verbose", action="store_true", help="include raw inventory and probe details")
    return parser.parse_args(argv)


def serial_quality(serial):
    normalized = re.sub(r"[^a-z0-9]", "", (serial or "").lower())
    if (len(normalized) < 6 or len(set(normalized)) < 3 or normalized in {
        "123456", "12345678", "123456789", "1234567890", "0123456789", "0123456789abcdef",
        "noserial", "unknown", "generic", "default", "none", "tobefilledbyoem",
    }):
        raise ValueError("USB serial is missing, generic or unreliable; use different dedicated media")
    inventory = json.loads(state.run("lsblk", "--json", "--nodeps", "--output", "TYPE,SERIAL"))
    if sum(row["type"] == "disk" and (row["serial"] or "").strip().casefold() == serial.strip().casefold()
           for row in inventory["blockdevices"]) != 1:
        raise ValueError("USB serial is not unique among currently visible disks")


def check_protected(inventory, extra):
    disk = inventory["device"]
    children = [disk, *disk.get("children", [])]
    aliases = {Path(inventory["selected_by_id"]).name}
    resolved = {Path(row["path"]) for row in children}
    uuids = {str(row.get(field)).casefold() for row in children for field in ("partuuid", "uuid")
             if row.get(field)}
    for path in [*REGISTRY_BASE.rglob("*.json"), *extra]:
        record = state.read_json(path)
        if not isinstance(record, dict):
            raise TypeError(f"Cannot interpret protected media registry {path}")
        # Registry paths are an independent source. Match both saved IDs and still-resolving aliases.
        if record.get("access") == "qualification":
            continue
        key = str(record.get("device_id", ""))
        whole = re.sub(r"-part[0-9]+$", "", key)
        if (whole in aliases or (key and (Path("/dev/disk/by-id") / key).resolve() in resolved)
                or any(str(record.get(field, "")).casefold() in uuids
                       for field in ("partition_uuid", "luks_uuid", "filesystem_uuid"))):
            raise ValueError(f"Device matches protected media recorded in {path}")
    if any((row.get("fstype") or "").casefold() in PROTECTED_TYPES
           or (row.get("parttype") or "").casefold() in SYSTEM_PARTTYPES
           or (row.get("partlabel") or "").casefold() == "efi system partition"
           for row in children):
        raise ValueError("Existing encrypted, system or aggregate-storage signatures require separate review")


def locations(environment):
    return (REGISTRY_BASE / environment, MOUNT_BASE / environment, RECORDS_BASE / environment)



def utilities():
    checks = {}
    for tool, (package, flag, minimum) in TOOLS.items():
        path = shutil.which(tool, path=SYSTEM_PATH)
        item = {"package": package, "path": path, "minimum": ".".join(map(str, minimum))}
        try:
            if not path:
                raise ValueError(f"{tool} is missing")
            probe = subprocess.run(
                [path, flag], stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=5,
                env={"PATH": SYSTEM_PATH, "LC_ALL": "C"},
            )
            output = (probe.stdout + probe.stderr).decode(errors="replace").strip()
            item["probe"] = output
            match = re.search(r"\b\d+(?:\.\d+)*", output)
            if probe.returncode or not match:
                raise ValueError(f"{tool} version check failed")
            item["version"] = match[0]
            version = tuple(map(int, match[0].split(".")))
            if version < minimum:
                raise ValueError(f"{tool} {match[0]} is below the supported minimum {item['minimum']}")
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            item.update(status="FAIL", detail=str(error))
        else:
            item.update(status="PASS", detail=item["version"])
        checks[tool] = item
    return checks


def has_mount_privilege():
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("CapEff:"):
            return bool(int(line.split()[1], 16) & (1 << 21))
    return False


def plan(args):
    tool_checks = utilities()
    host = {}
    blockers = [item["detail"] for item in tool_checks.values() if item["status"] == "FAIL"]
    missing_packages = sorted({item["package"] for item in tool_checks.values() if item["status"] == "FAIL"})
    remediation = []
    if missing_packages:
        remediation += ["sudo apt update", "sudo apt install " + " ".join(missing_packages)]

    def check(name, condition, detail, failure=None, *, status="FAIL"):
        outcome = "PASS" if condition else status
        message = detail if condition else (failure or detail)
        host[name] = {"status": outcome, "detail": message}
        if outcome == "FAIL":
            blockers.append(message)

    check("Linux block and mount interfaces", sys.platform.startswith("linux") and
          Path("/sys/class/block").is_dir() and Path("/proc/self/mountinfo").is_file(),
          "Linux sysfs and mountinfo are available", "Run on the Linux host with sysfs and mountinfo available")
    check("Python", sys.version_info >= (3, 11), sys.version.split()[0], "Use Python 3.11 or newer")
    udev_socket = Path("/run/udev/control")
    check("udev", udev_socket.is_socket(), "udev control socket is present",
          "udev runtime is unavailable; use the host or check sudo systemctl status systemd-udevd")
    try:
        operator = pwd.getpwnam(args.operator)
    except KeyError:
        operator = None
    check("Operator account", operator is not None and operator.pw_uid != 0,
          f"{args.operator} is a local non-root account", "Choose an existing non-root qualification account")
    env_ok = re.fullmatch(r"lab-ops-[a-zA-Z0-9_-]+", args.environment) and len(args.environment) <= 64
    check("Lab environment", env_ok, args.environment, "Use a fresh lab-ops-* environment of at most 64 characters")
    apply_requested = getattr(args, "apply", False) or getattr(args, "check_apply", False)
    privilege_status = "FAIL" if apply_requested or os.geteuid() == 0 else "NOT TESTED"
    root = os.geteuid() == 0
    check("Apply permissions", root and has_mount_privilege(), "Root with CAP_SYS_ADMIN",
          "Apply requires sudo on the host with CAP_SYS_ADMIN", status=privilege_status)
    check("Local terminal", sys.stdin.isatty() and sys.stderr.isatty(), "Interactive terminal available",
          "Use a local interactive terminal for apply", status="FAIL" if apply_requested else "NOT TESTED")

    inventory = {"selected_by_id": str(args.device.absolute()), "resolved_path": None, "device": None}
    if tool_checks["lsblk"]["status"] == "PASS":
        try:
            inventory = storage.usb_inventory(args.device)
        except (OSError, ValueError, KeyError) as error:
            check("Device inventory", False, str(error))
            remediation.append("Select the exact attached whole USB disk under /dev/disk/by-id/usb-*")
        else:
            check("Device inventory", True, "Whole-device inventory read")
    else:
        check("Device inventory", False, "Install lsblk to inspect the selected device", status="NOT TESTED")

    disk = inventory["device"]
    if disk:
        for name, probe, detail in (
            ("Device in use", lambda: storage.check_idle_usb(disk), "No mounts or active block holders"),
            ("USB serial", lambda: serial_quality(disk["serial"]), "Stable serial is unique among visible disks"),
            ("Protected media", lambda: check_protected(inventory, args.protect_registry), "No known protected identity or signature"),
        ):
            try:
                probe()
            except (ValueError, OSError, TypeError, KeyError) as error:
                check(name, False, str(error))
            else:
                check(name, True, detail)
        check("Capacity", disk["size"] >= MINIMUM_BYTES, "At least 640 MiB available on device",
              "At least 640 MiB of physical capacity is required")
        check("Device writable", not disk.get("ro"), "Disk is not marked read-only", "Device is read-only")
        if root:
            check("Block device access", os.access(inventory["resolved_path"], os.R_OK | os.W_OK, effective_ids=True),
                  "Read/write access to the selected block device", "Selected USB is not writable by the privileged process")

    volumes = []
    records = None
    if env_ok:
        registry, mount, records = locations(args.environment)
        ancestors = sorted({ancestor for target in (registry, mount, records) for ancestor in target.parents})
        unsafe = []
        for path in ancestors:
            if os.path.lexists(path):
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    unsafe.append(str(path))
        check("Protected host parents", not unsafe, "Existing parents are root-owned and protected",
              "Repair unsafe host parents: " + ", ".join(unsafe))
        check("Fresh host paths", not any(os.path.lexists(path) for path in (registry, mount, records)),
              "No existing environment paths", "This environment already has host paths; choose a fresh environment")
        if root:
            writable = all(os.access(next(parent for parent in path.parents if parent.is_dir()),
                                     os.W_OK | os.X_OK, effective_ids=True) for path in (registry, mount, records))
            check("Host path access", writable, "Can create registry, mount and records directories",
                  "Run on a writable host with permission to create the Lab directories")
        suffix = state.digest(f"{disk['serial'] if disk else 'unknown'}:{args.environment}".encode())[:5]
        volumes = [
            {"role": role, "ca": name, "label": f"dbmap-lab-{role[0]}{suffix}",
             "mount": str(mount / role), "registry": str(registry / f"{role}.json")}
            for role, name in (("root", "dBmap-root-ca-1"), ("ica", "dBmap-ica-1-1"))
        ]
        check("Lab labels", not any((Path("/dev/disk/by-label") / vol["label"]).exists() for vol in volumes),
              "Proposed Lab labels are unused", "A proposed Lab filesystem label is already visible")

    untested = any(item["status"] == "NOT TESTED" for item in host.values())
    status = ("preflight rejected" if blockers else "ready for confirmation" if apply_requested else
              "plan passed; apply prerequisites not fully tested" if untested else "plan passed")
    for volume in volumes:
        reference = getattr(args, f"{volume['role']}_credential_ref", None)
        if reference is not None:
            try:
                volume["credential_ref"] = storage.credential_reference(reference)
            except ValueError as error:
                check(f"{volume['role'].upper()} credential reference", False, str(error))
    if blockers:
        status = "preflight rejected"
    return {
        **inventory, "environment": args.environment, "operator": args.operator,
        "capacity_minimum_bytes": MINIMUM_BYTES, "partition_plan": "GPT, 256 MiB Root, remainder ICA",
        "volumes": volumes, "records": str(records) if records else None, "blockers": blockers,
        "utilities": tool_checks, "host_prerequisites": host, "remediation": remediation,
        "status": status,
        "confirmation": (f"ERASE {disk['serial']} {Path(inventory['selected_by_id']).name} {args.environment}"
                         if disk else None),
    }


def confirm_device(operation):
    disk = operation["device"]
    print(
        f"Selected USB: {operation['selected_by_id']} ({operation['resolved_path']})\n"
        f"Model: {disk['model']} | serial: {disk['serial']} | {disk['size'] / 1024**2:.1f} MiB\n"
        "Continuing will replace this device’s partition table and filesystems. Existing data will be lost.\n"
        "Type the complete confirmation below without the single quotes.\n"
        f"'{operation['confirmation']}'\n"
        "Press Enter on an empty line or press Ctrl-C to cancel before any writes.",
        file=sys.stderr,
    )
    while True:
        print("Confirmation: ", end="", file=sys.stderr, flush=True)
        answer = input()
        if answer == operation["confirmation"]:
            return
        if not answer:
            raise ValueError("Operator cancelled at the confirmation prompt")
        print("Confirmation did not match. Retry the exact text without quotes, or press Enter to cancel.",
              file=sys.stderr)


def credential(role, *, distinct_from=None):
    use = (
        "You will need it during the offline Root ceremony and to unlock that volume for later Root work."
        if role == "Root"
        else "You will need it to unlock the ICA for physical qualification and later ICA sessions."
    )
    print(
        f"\n{role} LUKS2 volume. {use}\n"
        "Use at least 12 characters, with no NUL characters, and repeat the same text. Input is hidden.\n"
        "Root and ICA require independent passphrases. Retain them securely outside the USB.\n"
        "Press Enter on an empty passphrase prompt or press Ctrl-C to cancel before any writes.",
        file=sys.stderr,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            while True:
                first = getpass.getpass(f"New {role} LUKS passphrase: ")
                if not first:
                    raise ValueError(f"Operator cancelled at the {role} passphrase prompt")
                if len(first) < 12 or "\x00" in first:
                    print("Passphrase must contain at least 12 characters and no NUL characters. Try again.",
                          file=sys.stderr)
                    continue
                second = getpass.getpass(f"Repeat {role} LUKS passphrase: ")
                if not second:
                    raise ValueError(f"Operator cancelled at the {role} passphrase prompt")
                if first != second:
                    print("Passphrases did not match. Re-enter both entries for this volume.", file=sys.stderr)
                    continue
                password = first.encode()
                if password == distinct_from:
                    print("ICA must use a different passphrase from Root. Try again.", file=sys.stderr)
                    continue
                return password
        except getpass.GetPassWarning as error:
            raise ValueError("A terminal with hidden input is required") from error


def run(*args, data=None):
    env = {"PATH": SYSTEM_PATH, "LC_ALL": "C"}
    result = subprocess.run(args, input=data if data is not None else b"", check=False,
                            capture_output=True, env=env)
    if result.returncode:
        # Never echo subprocess input (which may contain an unlock credential).
        detail = (result.stderr.decode(errors="replace").strip()
                  if args[0] != "cryptsetup" or data is None else "check the selected device and unlock input")
        raise ValueError(f"{args[0]} failed (exit {result.returncode}): {detail}")
    return result.stdout.decode().strip()


def protected_directory(path):
    if path.parent != path:
        protected_directory(path.parent)
    if not os.path.lexists(path):
        path.mkdir(mode=0o755)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f"Expected a protected root-owned directory at {path}")


def prepare_host_paths(environment, operator):
    registry, mount, records = locations(environment)
    for path in (registry, mount, records):
        protected_directory(path.parent)
        # Never take ownership of an existing directory.
        path.mkdir(mode=0o755)
    os.chown(records, operator.pw_uid, operator.pw_gid)
    records.chmod(0o700)
    for role in ("root", "ica"):
        (mount / role).mkdir(mode=0o755)


def provision_volume(args, operation, volume, number, partition_id, passphrase, operator):
    inventory = storage.usb_inventory(args.device)
    if (inventory["resolved_path"] != operation["resolved_path"]
            or inventory["device"]["serial"] != operation["device"]["serial"]
            or inventory["device"]["size"] != operation["device"]["size"]
            or inventory["device"].get("ro")):
        raise ValueError("USB identity changed after partitioning")
    matches = [item for item in inventory["device"].get("children", []) if item["partuuid"] == partition_id]
    alias = Path(f"{args.device}-part{number}")
    partition = Path("/dev/disk/by-partuuid") / partition_id
    if len(matches) != 1 or alias.resolve(strict=True) != Path(matches[0]["path"]) \
            or partition.resolve(strict=True) != alias.resolve(strict=True):
        raise ValueError("New partition does not match the confirmed USB and PARTUUID")
    storage.check_idle_usb(inventory["device"])
    run("cryptsetup", "luksFormat", "--type", "luks2", "--cipher", "aes-xts-plain64",
        "--key-size", "512", "--pbkdf", "argon2id", "--batch-mode", "--key-file", "-", str(partition),
        data=passphrase)
    luks = run("cryptsetup", "luksUUID", str(partition))
    mapper = f"luks-{luks}"
    path = Path("/dev/mapper") / mapper
    mount = Path(volume["mount"])
    if path.exists():
        raise ValueError("Proposed mapper already exists")
    mounted = opened = False
    try:
        run("cryptsetup", "open", "--type", "luks2", "--key-file", "-", str(partition), mapper, data=passphrase)
        opened = True
        # Verify the just-opened mapper is bound to this partition before creating a filesystem.
        mapped = storage.check_mapping(path, partition, luks)
        sysdev = Path("/sys/dev/block") / mapped
        run("mkfs.ext4", "-L", volume["label"], str(path))
        run("udevadm", "trigger", "--action=change", str(sysdev.resolve()))
        run("udevadm", "settle", "--timeout=15")
        filesystem = run("blkid", "-p", "-s", "UUID", "-o", "value", str(path))
        entry = {
            "environment": args.environment, "ca": volume["ca"], "role": volume["role"],
            "access": "qualification", "mount": str(mount), "mapper": mapper, "device_id": alias.name,
            "partition_uuid": matches[0]["partuuid"], "luks_uuid": luks, "filesystem_uuid": filesystem,
            "label": volume["label"], "records": operation["records"],
        }
        if "credential_ref" in volume:
            entry["credential_ref"] = volume["credential_ref"]
        run("mount", "-t", "ext4", "-o", "rw,nodev,nosuid,noexec", str(path), str(mount))
        mounted = True
        storage.prepare_empty_lab_mount(entry, operator.pw_uid, operator.pw_gid)
    finally:
        if opened or path.exists():
            mapped = storage.check_mapping(path, partition, luks)
            if mounted or any(row[1] == mapped and row[3] == mount for row in storage.mounts()):
                run("umount", str(mount))
            run("cryptsetup", "close", mapper)
    if path.exists() or any(row[3] == mount for row in storage.mounts()):
        raise ValueError("Lab volume did not finish locked and unmounted")
    return entry


def apply(args, operation, *, on_mutation=None):
    if operation["blockers"]:
        raise ValueError("Preparation refused before confirmation. " + " | ".join(operation["blockers"]))
    confirm_device(operation)
    def prompt(role, *, distinct_from=None):
        reference = getattr(args, f"{role.lower()}_credential_ref", None)
        print(storage.credential_guidance(role.lower(), args.environment, reference), file=sys.stderr)
        return credential(role, distinct_from=distinct_from)

    root = prompt("Root")
    ica = prompt("ICA", distinct_from=root)
    operator = pwd.getpwnam(args.operator)
    partition_ids = [str(uuid.uuid4()) for _ in range(2)]
    layout = (f'label: gpt\nsize=256MiB, uuid={partition_ids[0]}, name="dBmap Lab Root"\n'
              f'uuid={partition_ids[1]}, name="dBmap Lab ICA"\n')
    # Re-sample identity, capacity, partition layout and use immediately before writes.
    check = plan(args)
    if check["blockers"]:
        raise ValueError("USB preflight changed after confirmation. " + " | ".join(check["blockers"]))
    if check != operation:
        raise ValueError("USB or preflight changed after confirmation; run a new plan")
    if on_mutation is not None:
        on_mutation()
    run("sfdisk", "--lock=nonblock", "--wipe", "always", "--wipe-partitions", "always",
        operation["selected_by_id"], data=layout.encode())
    run("udevadm", "settle", "--timeout=15")
    prepare_host_paths(args.environment, operator)
    entries = [
        provision_volume(args, operation, volume, number, partition_id, password, operator)
        for number, (volume, partition_id, password) in enumerate(
            zip(operation["volumes"], partition_ids, (root, ica), strict=True), start=1,
        )
    ]
    for volume, entry in zip(operation["volumes"], entries, strict=True):
        registry = Path(volume["registry"])
        state.write_new(registry, state.encode(entry))
        registry.chmod(0o644)
        storage.registry(registry, qualification=True)
        state.sync(registry.parent)
    return {
        "status": "prepared and locked", "volumes": entries, "records": operation["records"],
        "qualification_command": shlex.join([
            "python3", str(Path(__file__).with_name("lab.py").resolve()), "production-usb",
            "--device", operation["selected_by_id"], "--root-storage", operation["volumes"][0]["registry"],
            "--ica-storage", operation["volumes"][1]["registry"],
        ]),
    }



def render_plan(operation, verbose=False):
    disk = operation["device"]
    lines = ["Device identity"]
    if disk:
        lines.extend([
            f"  {operation['resolved_path']} | {disk['model']} | serial {disk['serial']} | {disk['size'] / 1024**2:.1f} MiB",
            f"  {operation['selected_by_id']}",
        ])
        for item in (disk, *disk.get("children", [])):
            lines.append(f"  {item['path']}  {item.get('fstype') or 'no filesystem'}  "
                         f"{', '.join(path for path in (item.get('mountpoints') or []) if path) or 'unmounted'}")
    else:
        lines.append("  NOT TESTED  Device identity unavailable")
    lines.append("Required utilities")
    lines.extend(f"  {item['status']}  {name}  {item['detail']}" for name, item in operation["utilities"].items())
    lines.append("Host prerequisites")
    host = operation["host_prerequisites"]
    if not verbose:
        passed = sum(item["status"] == "PASS" for item in host.values())
        if passed:
            lines.append(f"  PASS  {passed} host checks passed")
    lines.extend(f"  {item['status']}  {name}  {item['detail']}"
                 for name, item in host.items() if verbose or item["status"] != "PASS")
    lines += ["Storage layout", f"  {operation['partition_plan']} | separate LUKS2/ext4 volumes"]
    for volume in operation["volumes"]:
        lines += [f"  {volume['role']}  {volume['label']}  {volume['mount']}",
                  f"    Registry  {volume['registry']}"]
        if "credential_ref" in volume:
            lines.append(f"    Credential reference  {volume['credential_ref']}")
    lines += ["Planned changes", "  Confirmed apply erases the selected disk, creates both Lab volumes and locks them.",
              f"  Independent records  {operation['records']}", "Blockers and remediation"]
    lines.extend(f"  FAIL  {blocker}" for blocker in operation["blockers"])
    lines.extend(f"  {command}" for command in operation["remediation"])
    if not operation["blockers"]:
        lines.append("  PASS  No blockers detected")
    readiness = ("FAIL" if operation["blockers"] else
                 "WARNING" if "not fully tested" in operation["status"] else "PASS")
    lines.extend(["Final readiness status", f"  {readiness}  {operation['status']}"])
    if verbose:
        lines += ["Diagnostic detail", *pki_inspect.human_lines(operation)]
    return "\n".join(lines)


def main():
    args = parse()
    os.umask(0o022)
    mutation_started = False
    operation = {}

    def mark_mutation():
        nonlocal mutation_started
        mutation_started = True

    try:
        operation = plan(args)
        result = operation
        if args.apply:
            print(render_plan(operation, args.verbose), file=sys.stderr, flush=True)
            result = apply(args, operation, on_mutation=mark_mutation)
        if args.json:
            print(state.encode(result).decode(), end="")
        elif args.apply:
            print("PASS  Prepared and locked")
            print(result["qualification_command"])
        else:
            print(render_plan(result, args.verbose))
        return 1 if operation["blockers"] else 0
    except (ValueError, OSError, KeyError, TypeError, EOFError, KeyboardInterrupt) as error:
        status = "partial preparation" if mutation_started else "preflight rejected"
        detail = "Operator cancelled" if isinstance(error, (EOFError, KeyboardInterrupt)) else str(error)
        print(f"FAIL  {status}: {detail}", file=sys.stderr)
        if args.json:
            print(state.encode({**operation, "status": status, "error": detail,
                                "mutation_attempted": mutation_started}).decode(), end="")
        if args.apply:
            if mutation_started:
                print("Media mutation was attempted. Inspect the USB and host paths before retrying; "
                      "partial Lab preparation may need cleanup.", file=sys.stderr)
            else:
                print("Stopped before mutation. No USB media or host preparation paths were changed.",
                      file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
