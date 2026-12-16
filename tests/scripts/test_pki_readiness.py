import importlib
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def readiness(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    return importlib.import_module("lib.pki.readiness")


def configure_host(readiness, monkeypatch, processes):
    def which(tool, **_):
        return None if tool in {"busctl", "findmnt", "ss"} else f"/usr/bin/{tool}"

    def run(argv, **_):
        name = Path(argv[0]).name
        output = {
            "openssl": b"OpenSSL 3.5.10 11 Feb 2025",
            "cryptsetup": b"cryptsetup 2.6.1",
        }.get(name, b"")
        return SimpleNamespace(stdout=output, stderr=b"", returncode=0)

    monkeypatch.setattr(readiness.shutil, "which", which)
    monkeypatch.setattr(readiness.subprocess, "run", run)
    monkeypatch.setattr(readiness, "_process_names", lambda: set(processes))
    monkeypatch.setattr(readiness.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(
        Path, "is_socket", lambda self: str(self) == "/run/dbus/system_bus_socket"
    )


def test_read_only_host_readiness_checks_services_tools_and_authorization_limits(
    readiness,
    monkeypatch,
):
    configure_host(readiness, monkeypatch, {"udisksd", "polkitd"})
    checks = readiness.host_checks()
    by_name = {item["name"]: item for item in checks}
    assert readiness.passed(checks)
    assert by_name["UDisks service"]["status"] == "PASS"
    assert by_name["Polkit authorization service"]["status"] == "PASS"
    assert by_name["OpenSSL version"]["detail"] == "3.5.10"
    assert by_name["UDisks authorization"]["status"] == "NOT TESTED"
    assert by_name["Workstation mount authorization"]["status"] == "NOT TESTED"
    assert by_name["Optional evidence tool: ss"]["status"] == "NOT TESTED"


def test_missing_polkit_is_actionable_without_service_mutations(readiness, monkeypatch):
    configure_host(readiness, monkeypatch, {"udisksd"})
    checks = readiness.host_checks()
    polkit = next(
        item for item in checks if item["name"] == "Polkit authorization service"
    )
    assert polkit["status"] == "FAIL"
    assert "does not install or restart services" in polkit["remediation"]


def test_cryptsetup_lookup_uses_operator_path_and_parses_flagged_version(
    readiness, monkeypatch
):
    configure_host(readiness, monkeypatch, {"udisksd", "polkitd"})
    operator_path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    monkeypatch.setenv("PATH", operator_path)
    lookups = []

    def which(tool, path=None):
        lookups.append((tool, path))
        search_path = path if path is not None else readiness.os.environ["PATH"]
        if tool in {"busctl", "findmnt", "ss"}:
            return None
        if tool == "cryptsetup":
            return "/usr/sbin/cryptsetup" if "/usr/sbin" in search_path.split(":") else None
        return f"/usr/bin/{tool}"

    def run(argv, **kwargs):
        assert kwargs["env"]["PATH"] == operator_path
        return SimpleNamespace(
            stdout=b"cryptsetup 2.7.5 flags: UDEV BLKID KEYRING KERNEL_CAPI HW_OPAL",
            stderr=b"",
            returncode=0,
        )

    monkeypatch.setattr(readiness.shutil, "which", which)
    monkeypatch.setattr(readiness.subprocess, "run", run)
    checks = readiness.host_checks()
    by_name = {item["name"]: item for item in checks}
    assert by_name["Required tool: cryptsetup"]["status"] == "PASS"
    assert by_name["cryptsetup execution"]["status"] == "PASS"
    assert by_name["cryptsetup version"]["detail"] == "2.7.5"
    assert ("cryptsetup", None) in lookups


@pytest.mark.parametrize("failure", ["missing", "launch", "exit", "unrecognized-version"])
def test_cryptsetup_readiness_distinguishes_lookup_execution_and_version_failures(
    readiness, monkeypatch, failure
):
    configure_host(readiness, monkeypatch, {"udisksd", "polkitd"})
    original_which = readiness.shutil.which

    def which(tool, **kwargs):
        if failure == "missing" and tool == "cryptsetup":
            return None
        return original_which(tool, **kwargs)

    def run(argv, **_kwargs):
        if failure == "launch":
            raise PermissionError("not executable")
        if failure == "exit":
            return SimpleNamespace(stdout=b"", stderr=b"loader error", returncode=126)
        if failure == "unrecognized-version":
            return SimpleNamespace(stdout=b"unexpected output", stderr=b"", returncode=0)
        return SimpleNamespace(stdout=b"cryptsetup 2.7.5 flags: UDEV", stderr=b"", returncode=0)

    monkeypatch.setattr(readiness.shutil, "which", which)
    monkeypatch.setattr(readiness.subprocess, "run", run)
    checks = readiness.host_checks()
    by_name = {item["name"]: item for item in checks}

    if failure == "missing":
        assert by_name["Required tool: cryptsetup"]["status"] == "FAIL"
        assert "cryptsetup execution" not in by_name
        assert "cryptsetup version" not in by_name
    elif failure in {"launch", "exit"}:
        assert by_name["Required tool: cryptsetup"]["status"] == "PASS"
        assert by_name["cryptsetup execution"]["status"] == "FAIL"
        assert "cryptsetup version" not in by_name
    else:
        assert by_name["Required tool: cryptsetup"]["status"] == "PASS"
        assert by_name["cryptsetup execution"]["status"] == "PASS"
        assert by_name["cryptsetup version"]["status"] == "FAIL"
        assert "Version detection failed" in by_name["cryptsetup version"]["detail"]


def test_storage_preflight_checks_only_registered_luks_partitions_and_mount_placeholders(
    readiness,
    monkeypatch,
    tmp_path,
):
    root_mount, ica_mount = tmp_path / "root", tmp_path / "ica"
    root_mount.mkdir()
    ica_mount.mkdir()
    root = {
        "role": "root",
        "partition_uuid": "root-part",
        "luks_uuid": "root-luks",
        "filesystem_uuid": "root-fs",
        "mapper": "root-map",
        "label": "dbmap-lab-root",
        "device_id": "usb-root-part1",
        "mount": str(root_mount),
    }
    ica = {
        "role": "ica",
        "partition_uuid": "ica-part",
        "luks_uuid": "ica-luks",
        "filesystem_uuid": "ica-fs",
        "mapper": "ica-map",
        "label": "dbmap-lab-ica",
        "device_id": "usb-ica-part2",
        "mount": str(ica_mount),
    }
    monkeypatch.setattr(readiness.storage, "device_number", lambda _path: "8:1")
    monkeypatch.setattr(readiness.os, "access", lambda *_args, **_kwargs: False)
    original_lstat = Path.lstat

    def lstat(path):
        if path in {root_mount, ica_mount}:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    disk = {
        "children": [
            {"partuuid": "root-part", "path": "/dev/sda1", "fstype": "crypto_LUKS"},
            {"partuuid": "ica-part", "path": "/dev/sda2", "fstype": "crypto_LUKS"},
        ]
    }
    checks = readiness.registry_checks(
        {"root": root, "ica": ica}, disk, operator_uid=1000
    )
    by_name = {item["name"]: item for item in checks}
    assert by_name["ROOT registered USB partition"]["status"] == "PASS"
    assert by_name["ICA registered USB partition"]["status"] == "PASS"
    assert by_name["Separate Root and ICA storage"]["status"] == "PASS"
    assert by_name["Mounted filesystem identity and options"]["status"] == "NOT TESTED"
    assert (
        "never unlocks"
        in by_name["Mounted filesystem identity and options"]["remediation"]
    )


def test_missing_device_id_fails_registered_partition_readiness(
    readiness, monkeypatch, tmp_path
):
    mount = tmp_path / "root"
    mount.mkdir()
    entry = {
        "role": "root",
        "partition_uuid": "root-part",
        "luks_uuid": "root-luks",
        "filesystem_uuid": "root-fs",
        "mapper": "root-map",
        "label": "dbmap-lab-root",
        "mount": str(mount),
    }
    monkeypatch.setattr(readiness.os, "access", lambda *_args, **_kwargs: False)
    original_lstat = Path.lstat

    def lstat(path):
        if path == mount:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    checks = readiness.registry_checks(
        {"root": entry},
        {"children": [{"partuuid": "root-part", "fstype": "crypto_LUKS"}]},
        operator_uid=1000,
    )
    identity = next(item for item in checks if item["name"] == "ROOT registered USB partition")
    assert identity["status"] == "FAIL"
