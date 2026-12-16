"""Read-only, distribution-independent checks for Linux PKI qualification."""

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import storage

REQUIRED_TOOLS = (
    "openssl",
    "gpg",
    "gpgconf",
    "lsblk",
    "udisksctl",
    "mount",
    "umount",
    "sudo",
    "cryptsetup",
)
OPTIONAL_TOOLS = ("findmnt", "ss")
VERSION_PROBES = {
    "openssl": ("version", "OpenSSL", (3, 0)),
    "cryptsetup": ("--version", "cryptsetup", (2, 6)),
}
SERVICE_PROCESSES = {
    "UDisks service": "udisksd",
    "Polkit authorization service": "polkitd",
}


def check(name, passed, detail, remediation, *, status=None):
    return {
        "name": name,
        "status": status or ("PASS" if passed else "FAIL"),
        "detail": detail,
        "remediation": None if passed else remediation,
    }


def _process_names():
    names = set()
    try:
        entries = Path("/proc").iterdir()
    except OSError:
        return names
    for path in entries:
        if path.name.isdigit():
            try:
                names.add((path / "comm").read_text().strip())
            except OSError:
                continue
    return names


def _bus_services():
    busctl = shutil.which("busctl")
    if not busctl:
        return None
    try:
        result = subprocess.run(
            [busctl, "--system", "--no-pager", "list", "--no-legend"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=5,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode:
        return set()
    return {
        line.split()[0]
        for line in result.stdout.decode(errors="replace").splitlines()
        if line.split()
    }


def host_checks(*, require_terminal=False):
    terminal_available = sys.stdin.isatty() and sys.stderr.isatty()
    checks = [
        check(
            "Linux interfaces",
            sys.platform.startswith("linux")
            and Path("/sys/class/block").is_dir()
            and Path("/proc/self/mountinfo").is_file(),
            "Linux sysfs and mount information are available",
            "Run this read-only preflight on the Linux machine that will handle the USB.",
        ),
        check(
            "Python",
            sys.version_info >= (3, 11),
            sys.version.split()[0],
            "Use Python 3.11 or newer.",
        ),
        check(
            "Operator account",
            hasattr(os, "geteuid") and os.geteuid() != 0,
            "A non-root operator account is active",
            "Run qualification as the designated non-root operator; use sudo only when prompted.",
        ),
    ]
    checks.append(
        check(
            "Interactive terminal",
            terminal_available if require_terminal else True,
            "Interactive terminal is available"
            if terminal_available
            else "Not attached to an interactive terminal",
            "Run physical qualification from a local interactive terminal.",
            status=None if require_terminal or terminal_available else "NOT TESTED",
        )
    )
    for tool in REQUIRED_TOOLS:
        path = shutil.which(tool)
        checks.append(
            check(
                f"Required tool: {tool}",
                path is not None,
                path or "not found in the system executable path",
                f"Install the distribution package that provides {tool}, then rerun this read-only preflight.",
            )
        )
        if path and tool in VERSION_PROBES:
            flag, family, minimum = VERSION_PROBES[tool]
            display_name = "OpenSSL" if tool == "openssl" else "cryptsetup"
            try:
                probe = subprocess.run(
                    [path, flag],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                    timeout=5,
                    env={**os.environ, "LC_ALL": "C"},
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                checks.append(
                    check(
                        f"{tool} execution",
                        False,
                        f"Could not run {path}: {error}",
                        f"Check that {path} is executable and its runtime dependencies are available.",
                    )
                )
                continue
            if probe.returncode != 0:
                error_output = (probe.stderr or probe.stdout).decode(
                    errors="replace"
                ).strip()
                checks.append(
                    check(
                        f"{tool} execution",
                        False,
                        f"{path} exited with status {probe.returncode}"
                        + (f": {error_output}" if error_output else ""),
                        f"Check the {tool} executable and runtime dependencies; rerun its version command directly.",
                    )
                )
                continue
            checks.append(
                check(
                    f"{tool} execution",
                    True,
                    f"{path} executed successfully",
                    f"Check that {path} is executable and its runtime dependencies are available.",
                )
            )
            output = (probe.stdout + probe.stderr).decode(errors="replace")
            match = re.search(rf"{re.escape(family)}\s+(\d+(?:\.\d+)+)", output)
            version = tuple(map(int, match[1].split("."))) if match else ()
            detected = match is not None
            meets_minimum = detected and version >= minimum
            checks.append(
                check(
                    f"{display_name} version",
                    meets_minimum,
                    match[1]
                    if detected
                    else f"Version detection failed; {path} ran successfully but returned unrecognized output",
                    f"Confirm {path} reports a supported {tool} version "
                    f"({'.'.join(map(str, minimum))} or newer).",
                )
            )
    for tool in OPTIONAL_TOOLS:
        path = shutil.which(tool)
        checks.append(
            check(
                f"Optional evidence tool: {tool}",
                path is not None,
                path
                or "not available; active SSH issuance evidence will remain NOT TESTED",
                f"Install the distribution package that provides {tool} to observe active SSH evidence.",
                status="PASS" if path else "NOT TESTED",
            )
        )

    bus_socket = Path("/run/dbus/system_bus_socket").is_socket()
    checks.append(
        check(
            "System message bus",
            bus_socket,
            "System D-Bus socket is present"
            if bus_socket
            else "System D-Bus socket is unavailable",
            "Check the system message-bus service with the host's service manager; preflight does not start it.",
        )
    )
    services = _bus_services()
    running = _process_names()
    for label, process in SERVICE_PROCESSES.items():
        dbus_name = (
            "org.freedesktop.UDisks2"
            if process == "udisksd"
            else "org.freedesktop.PolicyKit1"
        )
        active = dbus_name in services if services is not None else process in running
        detail = (
            f"{dbus_name} owns a system-bus name"
            if services is not None
            else (
                f"{process} process is present"
                if active
                else f"{process} process was not observed"
            )
        )
        checks.append(
            check(
                label,
                active,
                detail,
                f"Check that {label} is installed and active on the system bus; preflight does not install or restart services.",
            )
        )

    ext4_available = False
    try:
        ext4_available = any(
            line.strip().split()[-1] == "ext4"
            for line in Path("/proc/filesystems").read_text().splitlines()
            if line.strip()
        )
    except OSError:
        pass
    checks.append(
        check(
            "Kernel ext4 support",
            ext4_available,
            "ext4 is listed by the kernel"
            if ext4_available
            else "ext4 is not listed by the kernel",
            "Use a kernel with ext4 support. Preflight will not load modules or alter kernel configuration.",
        )
    )
    checks.append(
        check(
            "UDisks authorization",
            False,
            "Interactive unlock authorization is not exercised by read-only preflight",
            "Use an active local operator session and approve the UDisks passphrase prompt when qualification requests it.",
            status="NOT TESTED",
        )
    )
    checks.append(
        check(
            "Workstation mount authorization",
            False,
            "sudo authorization is not invoked by read-only preflight",
            "Ensure the operator is authorized for the registered mount and unmount commands; the workstation credential is requested only when needed.",
            status="NOT TESTED",
        )
    )
    return checks


def registry_checks(entries, disk, *, operator_uid=None):
    checks = []
    partitions = {row.get("partuuid"): row for row in disk.get("children", [])}
    for role, entry in entries.items():
        partition = partitions.get(entry["partition_uuid"])
        device_id = entry.get("device_id")
        alias = (
            Path("/dev/disk/by-id") / device_id
            if isinstance(device_id, str) and device_id
            else None
        )
        try:
            alias_partition = (
                alias is not None
                and storage.device_number(alias)
                == storage.device_number(
                    Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
                )
            )
        except (OSError, ValueError):
            alias_partition = False
        identified = (
            partition is not None
            and alias_partition
            and partition.get("fstype") == "crypto_LUKS"
        )
        checks.append(
            check(
                f"{role.upper()} registered USB partition",
                identified,
                "Registry, selected USB partition and LUKS device identity agree"
                if identified
                else "Registry does not identify a LUKS partition on the selected USB",
                "Stop and verify the selected whole-device by-id path and root-owned registry; do not edit identity pins.",
            )
        )

        mount = Path(entry["mount"])
        try:
            info = mount.lstat()
            safe = (
                stat.S_ISDIR(info.st_mode)
                and info.st_uid == 0
                and not info.st_mode & 0o022
                and not any(mount.iterdir())
            )
            operator_writable = operator_uid is not None and os.access(
                mount,
                os.W_OK | os.X_OK,
                effective_ids=True,
            )
            safe = safe and not operator_writable
        except OSError:
            safe = False
        checks.append(
            check(
                f"{role.upper()} mount placeholder",
                safe,
                "Empty, root-owned and protected from operator writes"
                if safe
                else "Mount placeholder is missing, populated, writable by the operator, or insufficiently protected",
                "Stop and have the storage custodian verify the registered mountpoint before qualification.",
            )
        )
    if len(entries) == 2:
        left, right = entries.values()
        distinct = all(
            left[field] != right[field]
            for field in (
                "partition_uuid",
                "luks_uuid",
                "filesystem_uuid",
                "mapper",
                "label",
                "mount",
            )
        )
        checks.append(
            check(
                "Separate Root and ICA storage",
                distinct,
                "Root and ICA use distinct registered encrypted partitions"
                if distinct
                else "Root and ICA registries overlap",
                "Use the separately registered Root and ICA partitions; do not continue with overlapping identities.",
            )
        )
    checks.append(
        check(
            "Mounted filesystem identity and options",
            False,
            "Not inspected because the media remains locked; the storage guard verifies ext4 and nodev,nosuid,noexec after mount",
            "No action before qualification. This preflight never unlocks media merely to run readiness checks.",
            status="NOT TESTED",
        )
    )
    return checks


def passed(checks):
    return not any(item["status"] == "FAIL" for item in checks)
