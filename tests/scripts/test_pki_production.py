"""Production workflow qualification using disposable Lab keys and simulated media."""

import importlib
import os
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    mask = os.umask(0o077)
    try:
        yield importlib.import_module("lib.pki.admin")
    finally:
        os.umask(mask)


@pytest.mark.parametrize("fault", ["missing-device", "wrong-partition", "unmounted", "wrong-source", "unsafe-flags"])
def test_storage_guard_precedes_any_workspace_write(modules, tmp_path, monkeypatch, fault):
    admin = modules
    storage = admin.storage
    mount = tmp_path / "mount"
    mount.mkdir()
    records = tmp_path / "records"
    records.mkdir()
    workspace = mount / "dBmap-ica-1-1"
    entry = {
        "mount": str(mount), "ca": workspace.name, "role": "ica", "environment": "prod-test",
        "records": str(records), "partition_uuid": "aaaaaaaa",
    }
    monkeypatch.setattr(storage, "registry", lambda *_, **__: entry)

    def devices(_):
        if fault in {"missing-device", "wrong-partition"}:
            raise ValueError(fault)
        return Path("/dev/mock"), Path("/dev/mock-partition"), "253:7"

    monkeypatch.setattr(storage, "devices", devices)
    fd = os.open(mount, os.O_DIRECTORY)
    try:
        mount_id = next(line.split()[1] for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
                        if line.startswith("mnt_id:"))
    finally:
        os.close(fd)
    flags = {"rw", "nodev", "nosuid", "noexec"}
    if fault == "unsafe-flags":
        flags.remove("noexec")
    monkeypatch.setattr(storage, "mounts", lambda: [] if fault == "unmounted" else [
        (mount_id, "8:1" if fault == "wrong-source" else "253:7", "/", mount, flags, "ext4"),
    ])
    monkeypatch.setattr(admin, "new_workspace", lambda *_: pytest.fail("Signing initialization was reached"))
    with pytest.raises(ValueError):
        admin.execute(Namespace(command="init-issuer", workspace=workspace, environment="prod-test",
                                mode="production", operator="test", ca=workspace.name, storage=None))
    assert list(mount.iterdir()) == []


@pytest.fixture
def session(modules, tmp_path, monkeypatch):
    admin = modules
    state = admin.state
    lab = tmp_path / "lab"
    common = {"workspace": lab, "environment": "lab-ops-production-guard", "operator": "test", "mode": "lab"}
    admin.execute(Namespace(**common, command="lab-init", root_days=None, ica_days=None))
    issuer = lab / "issuer"
    csr = tmp_path / "leaf.csr"
    state.run("openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:secp384r1",
              "-sha384", "-noenc", "-subj", "/CN=hub.lab", "-out", str(csr),
              "-keyout", str(tmp_path / "leaf.key"))
    mount = tmp_path / "mount"
    mount.mkdir()
    workspace = mount / "dBmap-ica-1-1"
    issuer.rename(workspace)
    snapshot = state.current(workspace)
    records = tmp_path / "records"
    records.mkdir()
    entry = {
        "ca": workspace.name, "role": "ica", "environment": common["environment"], "partition_uuid": "aaaaaaaa",
        "mount": str(mount), "records": str(records),
        "fingerprint": admin.ca.issuer_details(snapshot)["ca_fingerprint_sha256"],
        "audit_key_sha256": state.digest((snapshot / "audit-public.pem").read_bytes()),
    }
    flags = {"mounted": True, "fail_lock": False, "locks": 0}
    monkeypatch.setattr(admin.storage, "registry", lambda *_, **__: entry)

    def devices(_):
        if not flags["mounted"]:
            raise ValueError("Unmounted test storage")
        return Path("/dev/mock"), Path("/dev/mock-partition"), "253:7"

    def mounts():
        if not flags["mounted"]:
            return []
        mount = Path(entry["mount"])
        fd = os.open(mount, os.O_DIRECTORY)
        try:
            mount_id = admin.storage.fd_mount_id(fd)
        finally:
            os.close(fd)
        return [(mount_id, "253:7", "/", mount, {"rw", "nodev", "nosuid", "noexec"}, "ext4")]

    def lock(_):
        flags["locks"] += 1
        if flags["fail_lock"]:
            raise ValueError("simulated interrupted lock")
        flags["mounted"] = False

    monkeypatch.setattr(admin.storage, "devices", devices)
    monkeypatch.setattr(admin.storage, "lock", lock)

    @contextmanager
    def transfer_mount(mount, destination):
        assert destination.is_relative_to(mount)
        yield

    monkeypatch.setattr(admin.storage, "transfer_mount", transfer_mount)
    monkeypatch.setattr(admin.storage, "mounts", mounts)
    monkeypatch.setattr(admin.recovery, "password", lambda *args: "test-only recovery password")
    monkeypatch.setattr(admin, "confirm", lambda *_: None)

    def execute(command, **kwargs):
        return admin.execute(Namespace(
            workspace=Path(entry["mount"]) / entry["ca"], environment=entry["environment"],
            operator="test", mode="lab", qualify_storage=True, storage=None, command=command, **kwargs,
        ))

    assert execute("issue-leaf", csr=csr, san=["DNS:hub.lab"], days=None)["serial"] == "01"
    return admin, entry, flags, execute


def test_finalize_interruption_retries_without_signing_and_transfer_is_optional(session, tmp_path, monkeypatch):
    admin, entry, flags, execute = session
    workspace = Path(entry["mount"]) / entry["ca"]
    snapshot = admin.state.current(workspace)
    original_serial = (snapshot / "serial").read_text()
    original_head = admin.state.audit_head(snapshot)
    batch = tmp_path / "batch"
    flags["fail_lock"] = True
    with pytest.raises(ValueError, match="interrupted lock"):
        execute("finalize", batch=batch, serial=["01"])
    assert (batch / "sealed" / "ica-backup.gpg").is_file()
    assert not (batch / "release").exists()
    assert admin.finalize.pending_path(entry).is_file()
    with pytest.raises(ValueError, match="pending ICA batch"):
        execute("crl", days=7)
    flags["fail_lock"] = False
    result = execute("finalize", batch=batch, serial=["01"])
    assert result["external_transfer"]["status"] == "pending"
    assert (batch / "release" / "01" / "issued.pem").is_file()
    assert execute("finalize", batch=batch, serial=["01"]) == result
    assert flags["locks"] == 2
    assert (admin.state.current(workspace) / "serial").read_text() == original_serial
    assert admin.state.audit_head(admin.state.current(workspace)) == original_head
    assert not flags["mounted"]

    destination = tmp_path / "remote" / "archive.gpg"
    failed = execute("transfer-backup", batch=batch, destination=destination, destination_mount=destination.parent)
    assert failed["external_transfer"]["status"] == "failed"
    assert (batch / "release").is_dir()
    destination.parent.mkdir()
    original_link = os.link

    def interrupt_link(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", interrupt_link)
    with pytest.raises(KeyboardInterrupt):
        execute("transfer-backup", batch=batch, destination=destination, destination_mount=destination.parent)
    assert not destination.exists()
    assert admin.state.read_json(batch / "transfer.json")["status"] == "pending"
    assert (batch / "release").is_dir()
    monkeypatch.setattr(os, "link", original_link)
    assert execute("transfer-backup", batch=batch, destination=destination, destination_mount=destination.parent)["external_transfer"]["status"] == "completed"
    assert destination.read_bytes() == Path(result["archive"]).read_bytes()


def test_recovery_rejects_stale_and_divergent_state_then_promotes_single_signer(session, tmp_path):
    admin, entry, flags, execute = session
    workspace = Path(entry["mount"]) / entry["ca"]
    first = execute("finalize", batch=tmp_path / "first", serial=["01"])
    flags["mounted"] = True
    execute("revoke", serial="01", reason="superseded")
    execute("crl", days=7)
    latest = execute("finalize", batch=tmp_path / "latest", serial=[])
    receipt = admin.finalize.latest_receipt(entry)
    assert receipt["checkpoint"] == latest["checkpoint"]
    initial = admin.state.current(workspace)
    with pytest.raises(ValueError, match="diverges"):
        admin.finalize.validate_lineage(initial, receipt | {"checkpoint": "0" * 64})
    original_index = (initial / "index").read_bytes()
    try:
        (initial / "index").write_bytes(original_index + b"\n")
        with pytest.raises(ValueError, match="same audit checkpoint"):
            admin.finalize.validate_lineage(initial, receipt)
    finally:
        (initial / "index").write_bytes(original_index)
    old_partition = entry["partition_uuid"]
    retired = tmp_path / "retired"
    workspace.rename(retired)
    new_mount = tmp_path / "replacement"
    new_mount.mkdir()
    entry.update(mount=str(new_mount), partition_uuid="bbbbbbbb")
    flags["mounted"] = True
    with pytest.raises(ValueError, match="latest approved"):
        execute("restore", archive=Path(first["archive"]), checkpoint=first["checkpoint"],
                retired_signer=old_partition)
    with pytest.raises(ValueError, match="retirement"):
        execute("restore", archive=Path(latest["archive"]), checkpoint=latest["checkpoint"],
                retired_signer=entry["partition_uuid"])
    result = execute("restore", archive=Path(latest["archive"]), checkpoint=latest["checkpoint"],
                     retired_signer=old_partition)
    assert result["state"]["next_serial"] == receipt["serial"]
    assert result["state"]["next_crl"] == receipt["crlnumber"]
    assert admin.state.audit_head(admin.state.current(new_mount / entry["ca"]))[0] == receipt["sequence"] + 1
    assert admin.state.audit_head(admin.state.current(retired))[0] == receipt["sequence"]
    renewed = execute("issue-leaf", csr=tmp_path / "leaf.csr", san=["DNS:hub.lab"], days=None)
    assert renewed["serial"] == receipt["serial"]


def test_unmounted_backup_destination_never_writes_to_host(modules, tmp_path):
    mount = tmp_path / "not-mounted"
    mount.mkdir()
    target = mount / "archive.gpg"
    with pytest.raises(ValueError, match="not mounted"), modules.storage.transfer_mount(mount, target):
        target.write_bytes(b"must not be written")
    assert not target.exists()


def test_qualification_mode_cannot_select_production_profile(modules, tmp_path, monkeypatch):
    monkeypatch.setattr(modules.storage, "registry", lambda *_, **__: pytest.fail("Storage was reached"))
    path = tmp_path / "ca"
    with pytest.raises(ValueError, match="disposable Lab identities"):
        modules.execute(Namespace(command="init-root", workspace=path, environment="production",
                                  mode="production", qualify_storage=True, operator="test"))
    assert not path.exists()
