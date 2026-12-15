"""Credential lookup, guided unlock and restart behavior without physical media."""

import importlib
import subprocess
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def qualification(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("pki.qualification")


def test_registry_edit_only_changes_nonsecret_reference(qualification, tmp_path, monkeypatch):
    command = importlib.import_module("pki.credential_reference")
    registry = tmp_path / "ica.json"
    initial = {"role": "ica", "environment": "lab-ops-test", "partition_uuid": "test-partition"}
    registry.write_bytes(qualification.state.encode(initial))
    registry.chmod(0o640)
    monkeypatch.setattr(command.os, "geteuid", lambda: 0)
    monkeypatch.setattr(command.storage, "registry", lambda path, **_: qualification.state.read_json(path))
    with pytest.raises(ValueError, match="non-secret reference"):
        command.update(registry, "unqualified secret-like input")
    assert qualification.state.read_json(registry) == initial
    command.update(registry, "vault:Lab ICA")
    assert qualification.state.read_json(registry) == initial | {"credential_ref": "vault:Lab ICA"}
    assert registry.stat().st_mode & 0o777 == 0o640
    command.update(registry, None)
    assert qualification.state.read_json(registry) == initial


@pytest.mark.parametrize("first_unlock_exits_successfully", [False, True])
def test_unlock_retry_verifies_mapper_before_mounting(qualification, tmp_path, monkeypatch, capsys,
                                                      first_unlock_exits_successfully):
    catalog = Namespace(results=[], qualification_workspaces={})
    usb = qualification.USB(catalog, Namespace())
    mount = tmp_path / "mount"
    mount.mkdir()
    entry = {"mount": str(mount), "mapper": "test-mapper", "ca": "test-ca", "role": "ica",
             "environment": "lab-ops-test", "credential_ref": "custody:LAB-010"}
    commands = []
    unlocked = False
    original_exists = Path.exists
    original_lstat = Path.lstat

    def exists(self):
        return unlocked if self == Path("/dev/mapper/test-mapper") else original_exists(self)

    def lstat(self):
        return Namespace(st_mode=0o40755, st_uid=0) if self == mount else original_lstat(self)

    def command(*args):
        nonlocal unlocked
        commands.append(args[0])
        if commands == ["udisksctl"]:
            if first_unlock_exits_successfully:
                return
            raise subprocess.CalledProcessError(1, args)
        if args[0] == "udisksctl":
            unlocked = True

    @contextmanager
    def guard(_entry, _workspace):
        assert unlocked
        yield

    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(qualification, "terminal_command", command)
    monkeypatch.setattr(qualification.storage, "approved_partition", lambda _: Path("/dev/test"))
    def devices(_):
        if not unlocked:
            raise ValueError("Expected encrypted mapper is locked or missing")
        return Path("/dev/mapper/test-mapper"), Path("/dev/test"), "253:2"

    monkeypatch.setattr(qualification.storage, "devices", devices)
    monkeypatch.setattr(qualification.storage, "mounts", list)
    monkeypatch.setattr(qualification.storage, "guarded", guard)
    assert usb.mounted(entry) == mount / "test-ca"
    assert commands == ["udisksctl", "udisksctl", "sudo"]
    output = capsys.readouterr().out
    assert "lab-ops-test | ICA volume" in output and "custody:LAB-010" in output
    assert "FAIL  Unlock ICA" in output and "PASS  Mount ICA" in output


def test_root_stays_locked_when_offline_check_fails_and_operator_cancels(qualification, tmp_path, monkeypatch):
    usb = qualification.USB(Namespace(results=[], qualification_workspaces={}), Namespace())
    answers = iter(["", "stop"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    def online():
        raise ValueError("non-loopback interfaces up")

    monkeypatch.setattr(qualification.storage, "offline", online)
    monkeypatch.setattr(qualification, "terminal_command", lambda *_: pytest.fail("Root was opened"))
    entry = {"mount": str(tmp_path), "mapper": "root", "ca": "test-root", "role": "root",
             "environment": "lab-ops-test"}
    with pytest.raises(InterruptedError, match="stopped"):
        usb.mounted(entry)
    assert usb.lab.results == [{"step": "Check ROOT storage: non-loopback interfaces up", "result": "FAIL"}]


def test_resume_skips_completed_ca_operations_and_refuses_uncertain_write(qualification, tmp_path):
    path = tmp_path / "qualification-state.json"
    binding = {"serial": "test-usb"}
    journal = qualification.Journal(path, binding, False)
    journal.start("Issue leaf 1")
    journal.finish("Issue leaf 1", {"serial": "01"})
    resumed = qualification.Journal(path, binding, True)
    usb = qualification.USB(Namespace(results=[]), Namespace())
    usb.journal = resumed
    result = usb.write_step("Issue leaf 1", [], lambda: pytest.fail("Repeated issuance"), "", "")
    assert result == {"serial": "01"}
    resumed.start("Issue leaf 2")
    with pytest.raises(ValueError, match="possibly committed"):
        qualification.Journal(path, binding, True).start("Issue leaf 2")
    with pytest.raises(ValueError, match="same device"):
        qualification.Journal(path, {"serial": "different"}, True)


def test_finalize_checkpoint_can_resume_same_operation(qualification, tmp_path):
    path = tmp_path / "qualification-state.json"
    journal = qualification.Journal(path, {}, False)
    journal.start("Finalize", repeatable=True)
    resumed = qualification.Journal(path, {}, True)
    resumed.start("Finalize", repeatable=True)
    resumed.finish("Finalize", {"backup": "verified"})
    assert qualification.Journal(path, {}, True).result("Finalize") == {"backup": "verified"}


def test_declined_ca_confirmation_clears_pending_without_recording_completion(qualification, tmp_path):
    def run_step(_title, _command, action, _effects, _expected):
        return action()

    usb = qualification.USB(Namespace(step=run_step), Namespace())
    usb.journal = qualification.Journal(tmp_path / "journal.json", {}, False)

    def declined():
        raise qualification.admin.OperationDeclined("Operator did not confirm")

    with pytest.raises(InterruptedError, match="declined"):
        usb.write_step("Issue leaf", [], declined, "", "")
    assert usb.journal.data["pending"] is None
    assert not usb.journal.done("Issue leaf")


def test_resume_skips_closed_ica_and_root_ceremonies(qualification, tmp_path, monkeypatch):
    def entry(role):
        return {"role": role, "mount": str(tmp_path / role), "environment": "lab-ops-test",
                "ca": f"test-{role}", "partition_uuid": role, "luks_uuid": role,
                "filesystem_uuid": role, "mapper": role, "label": role,
                "fingerprint": "cert-pin", "audit_key_sha256": "audit-pin"}

    root, ica = entry("root"), entry("ica")
    args = Namespace(device=Path("/dev/disk/by-id/usb-test"), root_storage=Path("root.json"),
                     ica_storage=Path("ica.json"), recovery_storage=None, backup_mount=None, archive=None,
                     recovery_anchor=None, retired_signer=None, resume=False, inspect_only=False)
    lab = Namespace(directory=tmp_path, operator="tester", results=[], evidence={})
    disk = {"serial": "test-usb"}
    initial = qualification.USB(lab, args)
    initial.start_journal(disk, [root, ica])
    completed = {
        "Close initial ICA request volume": None,
        "Close offline Root volume": None,
        "Verify original Root state": {"ca_fingerprint_sha256": "root-pin"},
        "Activate the disposable ICA": None,
        "Inspect activated ICA": {"ca_certificate": {"fingerprint_sha256": "cert-pin"},
                                  "audit": {"public_key_file_sha256": "audit-pin"}},
        "Verify backup, lock ICA and release artifacts": {"release": "test-release"},
    }
    for title, result in completed.items():
        initial.journal.finish(title, result)

    args.resume = True
    resumed = qualification.USB(lab, args)
    monkeypatch.setattr(qualification, "usb_inventory", lambda _: disk)
    monkeypatch.setattr(qualification, "read_entry", lambda _path, role, _disk: root if role == "root" else ica)
    monkeypatch.setattr(qualification, "require_locked", lambda _: None)
    monkeypatch.setattr("builtins.input", lambda _: "QUALIFY test-usb lab-ops-test")
    monkeypatch.setattr(resumed, "mounted", lambda _: pytest.fail("A completed volume was reopened"))
    reached = []
    monkeypatch.setattr(resumed, "issue_and_finalize", lambda *args: reached.append(args))
    resumed.run()
    assert reached and reached[0][1] == Path(ica["mount"]) / ica["ca"]
