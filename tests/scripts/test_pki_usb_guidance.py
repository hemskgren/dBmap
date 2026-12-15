"""Credential lookup, guided unlock and restart behavior without physical media."""

import importlib
import os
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

    def read_retry(_):
        assert commands == ["udisksctl"], "No Python input prompt should precede the actual unlock"
        return "retry"

    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("An echoing prompt was called"))
    monkeypatch.setattr(qualification.interactive, "hidden_input", read_retry)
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
    monkeypatch.setattr(qualification.interactive, "hidden_input", lambda _: "")

    def online():
        raise ValueError("non-loopback interfaces up")

    monkeypatch.setattr(qualification.storage, "offline", online)
    monkeypatch.setattr(qualification, "terminal_command", lambda *_: pytest.fail("Root was opened"))
    entry = {"mount": str(tmp_path), "mapper": "root", "ca": "test-root", "role": "root",
             "environment": "lab-ops-test"}
    with pytest.raises(qualification.interactive.Cancelled, match="cancelled"):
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
    def run_step(_title, _command, action, _effects, _expected, **_):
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
    monkeypatch.setattr(qualification, "usb_inventory", lambda *_args, **_kwargs: disk)
    monkeypatch.setattr(qualification, "read_entry", lambda _path, role, _disk: root if role == "root" else ica)
    monkeypatch.setattr(qualification, "require_locked", lambda _: None)
    monkeypatch.setattr(qualification.interactive, "hidden_input", lambda _: "QUALIFY test-usb lab-ops-test")
    monkeypatch.setattr(resumed, "mounted", lambda _: pytest.fail("A completed volume was reopened"))
    reached = []
    monkeypatch.setattr(resumed, "issue_and_finalize", lambda *args: reached.append(args))
    resumed.run()
    assert reached and reached[0][1] == Path(ica["mount"]) / ica["ca"]


def test_unexpected_confirmation_input_is_absent_from_output_and_reports(
    qualification, tmp_path, monkeypatch, capsys,
):
    runner = importlib.import_module("pki.lab")
    sentinel = "operator-test-credential-never-retain"
    answers = iter([sentinel, ""])
    monkeypatch.setattr(qualification.interactive, "hidden_input", lambda _: next(answers))
    monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: True)
    work = tmp_path / "qualification"

    def run(usb):
        qualification.Journal(usb.lab.directory / "qualification-state.json", {"device": "mock"}, False)
        qualification.interactive.confirm("QUALIFY test-usb lab-ops-test", "Confirm the test USB")

    monkeypatch.setattr(qualification.USB, "run", run)
    monkeypatch.setattr(runner.sys, "argv", ["lab.py", "production-usb", "--device", "/dev/mock",
                                            "--workspace", str(work), "--json", "--operator", "test"])
    mask = os.umask(0o077)
    try:
        assert runner.main() == 1
    finally:
        os.umask(mask)
    output = capsys.readouterr()
    assert "\n'QUALIFY test-usb lab-ops-test'\n" in output.err
    assert sentinel not in output.out + output.err
    assert '"result":"STOPPED"' in output.out
    for name in ("result.json", "qualification-state.json"):
        assert sentinel not in (work / name).read_text()


def test_shared_hidden_input_rejects_terminal_echo_fallback(qualification, monkeypatch):
    import warnings

    def unprotected(_):
        warnings.warn("would use echoing fallback", qualification.interactive.getpass.GetPassWarning, stacklevel=2)
        pytest.fail("A warning must stop input before fallback")

    monkeypatch.setattr(qualification.interactive.getpass, "getpass", unprotected)
    with pytest.raises(ValueError, match="terminal with hidden input"):
        qualification.interactive.hidden_input("Passphrase: ")


def test_backup_confirmation_retries_without_printing_input(qualification, monkeypatch, capsys):
    recovery = importlib.import_module("lib.pki.recovery")
    secret = "sample-backup-secret"
    answers = iter([secret, "wrong-repeated-value", secret, secret])
    monkeypatch.setattr(qualification.interactive, "hidden_input", lambda _: next(answers))
    assert recovery.password(True) == secret
    output = capsys.readouterr().err
    assert "encrypted CA backup passphrase" in output and "did not match" in output
    assert secret not in output and "wrong-repeated-value" not in output


def test_shared_confirmation_disables_real_terminal_echo():
    import pty
    import select
    import signal
    import sys

    child, terminal = pty.fork()
    if child == 0:
        program = (
            "from lib.pki.interactive import confirm; "
            "confirm('QUALIFY test-usb lab-ops-test', 'Confirm test media'); "
            "print('confirmed', flush=True)"
        )
        os.execv(sys.executable, [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); {program}"])

    def read_until(marker):
        output = b""
        while marker not in output:
            assert select.select([terminal], [], [], 5)[0], output
            data = os.read(terminal, 4096)
            assert data
            output += data
        return output

    try:
        display = read_until(b"Confirmation: ")
        sentinel = b"simulated-mistyped-credential"
        os.write(terminal, sentinel + b"\n")
        retry = read_until(b"Confirmation: ")
        os.write(terminal, b"QUALIFY test-usb lab-ops-test\n")
        completed = read_until(b"confirmed")
        assert b"'QUALIFY test-usb lab-ops-test'" in display
        assert b"Confirmation did not match" in retry
        assert sentinel not in display + retry + completed
        assert b"QUALIFY test-usb lab-ops-test" not in completed
    finally:
        os.close(terminal)
        try:
            os.kill(child, signal.SIGTERM)
        except ProcessLookupError:
            pass
        os.waitpid(child, 0)


@pytest.mark.parametrize("outcome", ["closed", "busy", "still mounted", "already locked"])
def test_storage_unmount_then_lock(qualification, tmp_path, monkeypatch, outcome):
    storage = qualification.storage
    mount = tmp_path / "mount"
    mapper = Path("/dev/mapper/mock-pki")
    partition = Path("/dev/mock-ica")
    entry = {"mount": str(mount), "mapper": mapper.name, "role": "ica",
             "partition_uuid": "mock-pki", "device_id": "mock-pki"}
    mounted = opened = outcome != "already locked"
    commands = []
    original_exists = Path.exists

    def exists(path):
        return opened if path == mapper else original_exists(path)

    def mounts():
        if mounted:
            yield ("12", "253:7", "/", mount, {"rw", "nodev", "nosuid", "noexec"}, "ext4")

    def command(*argv, remediation):
        nonlocal mounted, opened
        commands.append(argv)
        if argv[0] == "sudo":
            if outcome == "busy":
                raise ValueError("target is busy")
            mounted = outcome == "still mounted"
        else:
            assert not mounted
            opened = False

    @contextmanager
    def verified(selected):
        assert selected == entry and mounted
        yield

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(storage, "devices", lambda _: (mapper, partition, "253:7"))
    monkeypatch.setattr(storage, "mounts", mounts)
    monkeypatch.setattr(storage, "_verified_mount", verified)
    monkeypatch.setattr(storage, "lifecycle_command", command)
    unmount = ("sudo", "umount", "--", str(mount))
    if outcome in {"busy", "still mounted"}:
        with pytest.raises(ValueError, match="target is busy|lock was not attempted"):
            storage.lock(entry)
        assert commands == [unmount]
    else:
        storage.lock(entry)
        storage.require_locked(entry)
        assert commands == ([] if outcome == "already locked" else [
            unmount, ("udisksctl", "lock", "--block-device", str(partition), "--no-user-interaction"),
        ])


def test_lifecycle_preserves_command_stderr(qualification, monkeypatch):
    storage = qualification.storage
    monkeypatch.setattr(storage.subprocess, "run",
                        lambda *_, **__: subprocess.CompletedProcess([], 32, stderr="umount: target is busy\n"))
    with pytest.raises(ValueError, match="exit 32.*target is busy.*then retry"):
        storage.lifecycle_command("sudo", "umount", "--", "/mnt/test", remediation="Close users, then retry")


def test_resume_with_exported_request_and_locked_ica(qualification, tmp_path, monkeypatch):
    def entry(role):
        return dict.fromkeys(("partition_uuid", "luks_uuid", "filesystem_uuid", "mapper", "label"), role) | {
            "role": role, "mount": str(tmp_path / role), "environment": "lab-ops-test", "ca": f"test-{role}",
            "device_id": f"mock-pki-{role}",
        }

    root, ica = entry("root"), entry("ica")
    disk = {"serial": "test-usb"}
    args = Namespace(device=Path("/dev/disk/by-id/usb-test"), root_storage=Path("root.json"),
                     ica_storage=Path("ica.json"), recovery_storage=None, backup_mount=None, archive=None,
                     recovery_anchor=None, retired_signer=None, resume=False, inspect_only=False)
    lab = Namespace(directory=tmp_path, operator="tester", results=[], evidence={})
    initial = qualification.USB(lab, args)
    initial.start_journal(disk, [root, ica])
    initial.journal.finish("Initialize a disposable ICA request", {})
    initial.journal.finish("Export the public ICA request", {})
    args.resume = True
    resumed = qualification.USB(lab, args)
    monkeypatch.setattr(qualification, "usb_inventory", lambda *_args, **_kwargs: disk)
    monkeypatch.setattr(qualification, "read_entry", lambda _path, role, _disk: root if role == "root" else ica)
    monkeypatch.setattr(qualification.interactive, "confirm", lambda *_: None)
    monkeypatch.setattr(qualification.storage, "mounts", list)
    monkeypatch.setattr(qualification.storage, "lifecycle_command", lambda *_, **__: pytest.fail("Already locked"))
    monkeypatch.setattr(resumed, "operation", lambda *_: pytest.fail("A completed command was replayed"))

    def mount_next(selected):
        assert selected == root
        raise InterruptedError("Reached Root ceremony")

    monkeypatch.setattr(resumed, "mounted", mount_next)
    with pytest.raises(InterruptedError, match="Reached Root ceremony"):
        resumed.run()
    assert resumed.journal.done("Close initial ICA request volume")


def test_qualification_skips_generic_prompt_for_guarded_ca_commands(qualification, tmp_path, monkeypatch):
    runner = importlib.import_module("pki.lab")
    lab = runner.Lab(tmp_path, True, "tester")
    usb = qualification.USB(lab, Namespace())
    usb.journal = qualification.Journal(tmp_path / "journal.json", {}, False)
    entry = {"mount": str(tmp_path / "mount"), "environment": "lab-ops-test", "role": "ica", "ca": "ica"}
    prompts = []
    monkeypatch.setattr(qualification.interactive, "proceed", lambda text: prompts.append(text))
    monkeypatch.setattr(qualification.interactive, "confirm", lambda challenge, _context: prompts.append(challenge))
    monkeypatch.setattr(qualification.admin.sys.stdin, "isatty", lambda: True)

    def guarded(args):
        if args.command == "init-issuer":
            qualification.admin.confirm(args, entry["ca"])
        return {}

    monkeypatch.setattr(qualification.admin, "execute", guarded)
    usb.operation("Initialize", tmp_path / "ica.json", entry, "init-issuer", "--ca", "ica")
    assert prompts == ["lab/lab-ops-test/ica/init-issuer"]
    usb.operation("Finalize", tmp_path / "ica.json", entry, "finalize", "--batch", tmp_path / "batch")
    assert len(prompts) == 2 and prompts[-1].startswith("Run this step?")


def test_output_levels_keep_pins_and_preserve_technical_metadata(qualification):
    presentation = qualification.presentation
    data = {"identity": {"fingerprint_sha256": "cert-pin", "partition_uuid": "test-uuid", "model": None}}
    brief = "\n".join(presentation.human_lines(data))
    details = "\n".join(presentation.human_lines(data, details=True))
    assert "cert-pin" in brief and "test-uuid" not in brief and "Model" not in brief
    assert "cert-pin" in details and "test-uuid" in details and "Model" in details
