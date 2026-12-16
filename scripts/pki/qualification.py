"""Production-operation qualification on disposable Lab state."""

import os
import shlex
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from lib.pki import (
    admin,
    finalize,
    interactive,
    presentation,
    readiness,
    registry_pins,
    state,
    storage,
)
from pki import offline

SCRIPTS = Path(__file__).resolve().parents[1]
PHYSICAL_ONLY = (
    "Physical USB and separate unlock credentials",
    "Root ceremony on a disconnected machine",
    "ICA with active outbound SSH",
    "Real external backup mount",
    "Witnessed recovery on a second machine",
)


def simulated(directory):
    report = directory / "pytest.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        str(SCRIPTS.parent / "tests" / "scripts" / "test_pki_production.py"),
        "--junitxml",
        str(report),
        "--basetemp",
        str(directory / "cases"),
    ]
    result = subprocess.run(
        command, cwd=SCRIPTS.parent, capture_output=True, check=False
    )
    state.write_new(directory / "pytest.log", result.stdout + result.stderr)
    checks = []
    if report.is_file():
        for case in ET.parse(report).iter("testcase"):
            status = (
                "FAIL"
                if case.find("failure") is not None or case.find("error") is not None
                else ("NOT TESTED" if case.find("skipped") is not None else "PASS")
            )
            checks.append({"step": case.attrib["name"], "result": status})
    checks += [{"step": name, "result": "NOT TESTED"} for name in PHYSICAL_ONLY]
    if result.returncode or not any(item["result"] == "PASS" for item in checks):
        checks.append(
            {"step": "Run simulated suite (see pytest.log)", "result": "FAIL"}
        )
    workspaces = sorted(
        str(path.parent)
        for path in (directory / "cases").glob("*/lab/root/current")
        if not path.parents[2].is_symlink()
    )
    return (
        checks,
        result.returncode == 0 and report.is_file(),
        {
            "test_log": str(directory / "pytest.log"),
            "junit": str(report),
            "lab_root_inspection": [
                f"{SCRIPTS / 'pki_inspect.py'} overview {path}" for path in workspaces
            ],
        },
    )


def usb_inventory(device, *, details=False):
    inventory = storage.usb_inventory(device)
    disk = inventory["device"]
    if details:
        print("\n".join(presentation.human_lines(inventory, details=True)))
    else:
        identity = {key: disk.get(key) for key in ("path", "model", "serial", "size")}
        print("Device identity")
        print("\n".join(presentation.human_lines(identity, 1)))
        print("Storage layout")
        for item in (disk, *disk.get("children", [])):
            locations = ", ".join(
                path for path in (item.get("mountpoints") or []) if path
            )
            print(
                f"  - {item['path']}  {item.get('fstype') or 'no filesystem'}  {locations or 'unmounted'}"
            )
    storage.check_idle_usb(disk)
    return disk


def read_entry(path, role, disk):
    entry = storage.registry(path, qualification=True)
    partitions = {
        row["partuuid"]: Path(row["path"]) for row in disk.get("children", [])
    }
    if entry["role"] != role or (Path("/dev/disk/by-id") / entry["device_id"]).resolve(
        strict=True
    ) != partitions.get(entry["partition_uuid"]):
        raise ValueError(
            f"{role} registry does not identify a partition of the selected Lab USB"
        )
    return entry


def require_locked(entry):
    storage.require_locked(entry)


def ssh_active():
    try:
        # --processes limits the observation to established connections visible to this user.
        lines = state.run("ss", "-Htnp", "state", "established").decode()
    except (OSError, ValueError):
        return False
    return '("ssh",pid=' in lines


def terminal_command(*command, show_command=False):
    if show_command:
        print(shlex.join(command), flush=True)
    subprocess.run(command, stdout=sys.stderr, check=True)


def run_csr(command):
    state.run(*command)


class Journal:
    """Checkpoint completed steps; never guess whether an interrupted CA write committed."""

    def __init__(self, path, binding, resume):
        self.path = path
        if resume:
            self.data = state.read_json(path)
            if self.data["binding"] != binding:
                raise ValueError(
                    "Resume requires the same device, registries, operator and qualification inputs"
                )
        else:
            self.data = {"binding": binding, "completed": {}, "pending": None}
            state.write_new(path, state.encode(self.data))
            state.sync(path.parent)

    def done(self, title):
        return title in self.data["completed"]

    def result(self, title):
        return self.data["completed"][title]

    def start(self, title, *, repeatable=False):
        pending = self.data["pending"]
        if pending and (pending != title or not repeatable):
            raise ValueError(
                f"Uncertain outcome for {pending}. Inspect the CA audit and batch before any retry; "
                "the runner will not repeat a possibly committed operation"
            )
        self.data["pending"] = title
        state.replace_json(self.path, self.data)

    def decline(self):
        self.data["pending"] = None
        state.replace_json(self.path, self.data)

    def finish(self, title, result):
        if self.data["pending"] not in (None, title):
            raise ValueError("A different qualification operation is pending")
        self.data["completed"][title] = result
        self.data["pending"] = None
        state.replace_json(self.path, self.data)


class USB:
    def __init__(self, lab, args):
        self.lab = lab
        self.args = args
        self.open_entries = {}
        self.journal = None

    def start_journal(self, disk, entries):
        args = self.args
        binding = {
            "device": str(args.device.absolute()),
            "serial": disk["serial"],
            "operator": self.lab.operator,
            "arguments": {
                name: str(getattr(args, name))
                for name in (
                    "root_storage",
                    "ica_storage",
                    "recovery_storage",
                    "backup_mount",
                    "archive",
                    "recovery_anchor",
                    "retired_signer",
                )
            },
            "volumes": [
                {
                    key: value
                    for key, value in entry.items()
                    if key
                    not in {
                        "credential_ref",
                        "fingerprint",
                        "audit_key_sha256",
                        "pin_enrollment_history",
                    }
                }
                for entry in entries
            ],
        }
        self.journal = Journal(
            self.lab.directory / "qualification-state.json", binding, args.resume
        )
        pending = self.journal.data["pending"]
        if pending and not pending.startswith(
            (
                "Verify backup, lock ICA",
                "Repeat finalize",
                "Finalize recovered",
                "Transfer encrypted",
            )
        ):
            raise ValueError(
                f"Uncertain outcome for {pending}. Inspect CA audit/state before any further action; "
                "the runner will not repeat it"
            )

    def saved(self, title):
        if self.journal.done(title):
            self.record(f"{title} (recorded earlier)", "PASS")
            return True
        return False

    def inspect(self, title, *args, **kwargs):
        if self.saved(title):
            return self.journal.result(title)
        result = self.lab.inspect(title, *args, **kwargs)
        self.journal.finish(title, result)
        return result

    def write_step(
        self,
        title,
        command,
        action,
        effects,
        expected,
        *,
        repeatable=False,
        confirm_step=True,
    ):
        if self.saved(title):
            return self.journal.result(title)

        def execute():
            self.journal.start(title, repeatable=repeatable)
            try:
                result = action()
            except admin.OperationDeclined as error:
                self.journal.decline()
                raise InterruptedError(
                    "Operator declined the controlled command"
                ) from error
            if isinstance(result, dict) and (
                result.get("external_transfer", {}).get("status") == "failed"
            ):
                reason = result["external_transfer"].get(
                    "reason", "See the retained transfer status"
                )
                raise ValueError(
                    f"External backup transfer failed: {reason}. Public release remains available. "
                    "Correct the destination and resume to retry the transfer."
                )
            self.journal.finish(title, result)
            return result

        return self.lab.step(
            title, command, execute, effects, expected, confirm_step=confirm_step
        )

    def operation(self, title, registry, entry, *args):
        path = Path(entry["mount"]) / entry["ca"]
        argv = [
            "--workspace",
            str(path),
            "--mode",
            "lab",
            "--qualify-storage",
            "--environment",
            entry["environment"],
            "--operator",
            self.lab.operator,
            "--storage",
            str(registry),
            *map(str, args),
        ]
        return self.write_step(
            title,
            [sys.executable, str(SCRIPTS / "pki" / "offline.py"), *argv],
            lambda: admin.execute(offline.parse(argv)),
            f"Use the qualified {entry['role']} mount at {entry['mount']} and Lab CA {entry['ca']}.",
            "The guarded command completes and records its result.",
            repeatable=args[0] in {"finalize", "transfer-backup"},
            confirm_step=args[0] in {"finalize", "transfer-backup"},
        )

    def enroll_pins(self, registry, entry, pins, disk):
        _, missing = registry_pins.inspect(registry, pins, qualification=True)
        if not missing:
            return entry
        print("Witnessed CA identity")
        print(f"  Certificate SHA-256  {pins['fingerprint']}")
        print(f"  Audit key SHA-256    {pins['audit_key_sha256']}")
        print("Compare both values with independent ceremony records.")
        expected = state.digest(Path(registry).read_bytes())
        command = [
            "sudo",
            sys.executable,
            str(SCRIPTS / "pki" / "registry_pins.py"),
            str(registry),
            "--qualification",
            "--expected-sha256",
            expected,
            "--fingerprint",
            pins["fingerprint"],
            "--audit-key-sha256",
            pins["audit_key_sha256"],
            "--operator",
            self.lab.operator,
        ]
        terminal_command(*command, show_command=self.lab.details)
        updated = read_entry(registry, entry["role"], disk)
        if any(updated.get(field) != value for field, value in pins.items()):
            raise ValueError(
                f"{entry['role'].upper()} registry pins differ after enrollment"
            )
        return updated

    def show_preflight(self, checks):
        failures = [item for item in checks if item["status"] == "FAIL"]
        untested = sum(item["status"] == "NOT TESTED" for item in checks)
        print(
            f"{'FAIL' if failures else 'PASS'}  Linux readiness: "
            f"{len(checks) - len(failures)} checks passed or not tested; "
            f"{len(failures)} blockers; {untested} not tested"
        )
        if getattr(self.lab, "details", False) or failures:
            for item in checks:
                if self.lab.details or item["status"] == "FAIL":
                    print(f"{item['status']}  {item['name']}: {item['detail']}")
                    if item["remediation"]:
                        print(f"  Next: {item['remediation']}")
        self.lab.evidence["readiness"] = checks
        if failures:
            raise ValueError(
                "Resolve the Linux readiness blockers before USB qualification"
            )

    def record(self, title, outcome):
        print(f"{outcome}  {title}", flush=True)
        self.lab.results.append({"step": title, "result": outcome})

    def mounted(self, entry):
        mount = Path(entry["mount"])
        workspace = mount / entry["ca"]
        mapper = Path("/dev/mapper") / entry["mapper"]
        role = entry["role"].upper()
        while True:
            step = f"Check {role} storage"
            try:
                if entry["role"] == "root":
                    storage.offline()
                partition = storage.approved_partition(entry)
                mounted = any(item[3] == mount for item in storage.mounts())
                if not mounted and not mapper.exists():
                    step = f"Unlock {role}"
                    print(
                        storage.credential_guidance(
                            entry["role"],
                            entry["environment"],
                            entry.get("credential_ref"),
                        )
                    )
                    print(
                        f"The next prompt requires the {role} volume passphrase. Input is hidden. "
                        "Press Ctrl-C to cancel.",
                        flush=True,
                    )
                    self.open_entries[str(mount)] = entry
                    terminal_command(
                        "udisksctl", "unlock", "--block-device", str(partition)
                    )
                # A successful command alone is insufficient. Verify the expected cleartext mapping.
                step = f"Unlock {role}" if not mounted else f"Verify mounted {role}"
                _, _, mapped = storage.devices(entry)
                self.open_entries[str(mount)] = entry
                locations = [row[3] for row in storage.mounts() if row[1] == mapped]
                if any(location != mount for location in locations):
                    raise ValueError(
                        f"Mapper is mounted at an unexpected path: {locations}; unmount it before retrying"
                    )
                self.record(f"Unlock {role} verified", "PASS")
                if not locations:
                    step = f"Mount {role}"
                    info = mount.lstat()
                    if (
                        not stat.S_ISDIR(info.st_mode)
                        or info.st_uid != 0
                        or info.st_mode & 0o022
                        or any(mount.iterdir())
                    ):
                        raise ValueError(
                            "Expected an empty, root-owned mountpoint protected from operator writes"
                        )
                    print(
                        "If sudo prompts, use your workstation sudo credential.",
                        flush=True,
                    )
                    terminal_command(*storage.mount_command(mapper, mount))
                else:
                    step = f"Verify mounted {role}"
                with storage.guarded(entry, workspace):
                    pass
                self.record(step, "PASS")
                self.lab.qualification_workspaces[entry["role"]] = str(workspace)
                return workspace
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                self.record(f"{step}: {error}", "FAIL")
                print(
                    "Check the registered USB, use the displayed credential, and resolve any UDisks or sudo error. "
                    "For Root, verify that all non-loopback interfaces are down. "
                    "If another location mounted the volume, unmount it before retrying. "
                    "If UDisks opened a different mapper name, lock it and open the registered mapping."
                )
                interactive.proceed(
                    "Type retry to try again, or press Enter to stop (input hidden): ",
                    answer="retry",
                )

    def cleanup(self):
        for entry in list(self.open_entries.values()):
            try:
                storage.lock(entry, non_interactive=True)
            except (OSError, ValueError) as error:
                self.record(
                    f"Lock {entry['role'].upper()}: {error}. Inspect and close the registered mapper manually",
                    "FAIL",
                )

    def close(self, entry, title):
        while True:
            try:
                storage.lock(entry)
                break
            except (OSError, ValueError) as error:
                self.record(f"{title}: {error}", "FAIL")
                interactive.proceed(
                    "Type retry after resolving storage or press Enter to stop (input hidden): ",
                    answer="retry",
                )
        self.open_entries.pop(entry["mount"], None)
        self.record(title, "PASS")
        self.journal.finish(title, None)

    def run(self):
        lab, args = self.lab, self.args
        if not args.inspect_only:
            self.show_preflight(readiness.host_checks(require_terminal=True))
        disk = usb_inventory(args.device, details=getattr(lab, "details", False))
        lab.evidence["usb_inventory"] = {
            "selected_by_id": str(args.device),
            "device": disk,
        }
        if args.inspect_only:
            lab.results.append(
                {"step": "Read-only physical media identification", "result": "PASS"}
            )
            return
        if args.recovery_storage:
            self.recover(disk)
            return
        if not args.root_storage or not args.ica_storage:
            raise ValueError(
                "Supply both approved Lab registries or use --inspect-only"
            )
        root = read_entry(args.root_storage, "root", disk)
        ica = read_entry(args.ica_storage, "ica", disk)
        if root["environment"] != ica["environment"]:
            raise ValueError("Root and ICA must belong to the same Lab environment")
        if any(
            root[field] == ica[field]
            for field in (
                "partition_uuid",
                "luks_uuid",
                "filesystem_uuid",
                "mapper",
                "label",
                "mount",
            )
        ):
            raise ValueError("Root and ICA must use distinct encrypted partitions")
        checks = readiness.registry_checks(
            {"root": root, "ica": ica}, disk, operator_uid=os.geteuid()
        )
        for entry in (root, ica):
            try:
                storage.require_locked(entry)
            except (OSError, ValueError) as error:
                checks.append(
                    {
                        "name": f"{entry['role'].upper()} volume lock state",
                        "status": "FAIL",
                        "detail": str(error),
                        "remediation": "Unmount normally and lock the registered volume before qualification.",
                    }
                )
            else:
                checks.append(
                    {
                        "name": f"{entry['role'].upper()} volume lock state",
                        "status": "PASS",
                        "detail": "Registered encrypted volume is locked and unmounted",
                        "remediation": None,
                    }
                )
        self.show_preflight(checks)
        if not args.resume and any(
            field in entry
            for entry in (root, ica)
            for field in registry_pins.PIN_FIELDS
        ):
            raise ValueError(
                "A new qualification cannot reuse existing identity pins; use the matching resume workspace or separately prepared Lab media"
            )
        label = f"QUALIFY {disk['serial']} {root['environment']}"
        interactive.confirm(
            label,
            f"Qualify dedicated disposable USB {args.device} in {root['environment']}.",
        )
        lab.environment = root["environment"]
        self.start_journal(disk, [root, ica])
        require_locked(root)
        require_locked(ica)
        request = lab.directory / "ica-request"
        if not self.saved("Close initial ICA request volume"):
            if not self.saved("Export the public ICA request"):
                issuer = self.mounted(ica)
                wrong_partition = ica | {"partition_uuid": root["partition_uuid"]}
                try:
                    with storage.guarded(wrong_partition, issuer):
                        pass
                except ValueError:
                    self.record(
                        "Reject a mismatched physical partition without writing", "PASS"
                    )
                else:
                    raise ValueError(
                        "Storage guard accepted a mismatched physical partition"
                    )
                self.operation(
                    "Initialize a disposable ICA request",
                    args.ica_storage,
                    ica,
                    "init-issuer",
                    "--ca",
                    ica["ca"],
                )
                self.operation(
                    "Export the public ICA request",
                    args.ica_storage,
                    ica,
                    "export",
                    request,
                )
            self.close(ica, "Close initial ICA request volume")

        original_root = lab.directory / "original-root"
        trust_step = "Verify original Root state"
        if not self.saved("Close offline Root volume"):
            if not self.saved("Export original trust anchor and ICA"):
                print(
                    "Disconnect the network and bring down every non-loopback interface before mounting Root."
                )
                root_workspace = self.mounted(root)
                self.operation(
                    "Initialize the disposable offline Root",
                    args.root_storage,
                    root,
                    "init-root",
                    "--ca",
                    root["ca"],
                )
                self.inspect(
                    trust_step,
                    "verify-state",
                    root_workspace,
                    expected="The original Lab root and audit state verify.",
                )
                root_identity = self.inspect(
                    "Inspect original Root identity",
                    "overview",
                    root_workspace,
                    expected="Compare the Root certificate and audit-key hashes with independent ceremony records.",
                )
                root_pins = {
                    "fingerprint": root_identity["ca_certificate"][
                        "fingerprint_sha256"
                    ],
                    "audit_key_sha256": root_identity["audit"][
                        "public_key_file_sha256"
                    ],
                }
                root = self.enroll_pins(args.root_storage, root, root_pins, disk)
                signed = self.operation(
                    "Sign the disposable ICA",
                    args.root_storage,
                    root,
                    "issue-ica",
                    "--name",
                    ica["ca"],
                    "--csr",
                    request / "request.pem",
                )
                self.operation(
                    "Export original trust anchor and ICA",
                    args.root_storage,
                    root,
                    "export",
                    original_root,
                    "--serial",
                    signed["serial"],
                )
            self.close(root, "Close offline Root volume")
        trusted_root = self.journal.result(trust_step)
        identity_step = "Inspect original Root identity"
        if self.journal.done(identity_step):
            root_identity = self.journal.result(identity_step)
        else:
            print("Root identity pins are not recorded in this resume workspace.")
            print(
                "Disconnect the network and bring down every non-loopback interface before reopening Root for read-only identity review."
            )
            root_workspace = self.mounted(root)
            self.inspect(
                "Verify Root state before pin enrollment",
                "verify-state",
                root_workspace,
                expected="The Root state matches its certificate, key and audit journal.",
            )
            root_identity = self.inspect(
                identity_step,
                "overview",
                root_workspace,
                expected="Compare the Root certificate and audit-key hashes with independent ceremony records.",
            )
            root_pins = {
                "fingerprint": root_identity["ca_certificate"]["fingerprint_sha256"],
                "audit_key_sha256": root_identity["audit"]["public_key_file_sha256"],
            }
            root = self.enroll_pins(args.root_storage, root, root_pins, disk)
            self.close(root, "Close offline Root volume")
        root_pins = {
            "fingerprint": root_identity["ca_certificate"]["fingerprint_sha256"],
            "audit_key_sha256": root_identity["audit"]["public_key_file_sha256"],
        }
        root = self.enroll_pins(args.root_storage, root, root_pins, disk)
        if root.get("fingerprint") != trusted_root["ca_fingerprint_sha256"]:
            raise ValueError(
                "Root registry certificate pin differs from the independently inspected Root identity"
            )
        require_locked(root)
        print(
            "Root is closed. You may reconnect networking and open your approved outbound SSH session."
        )
        issuer = self.mount_for_finalize(
            ica,
            "Verify backup, lock ICA and release artifacts",
            lab.directory / "batch",
        )
        self.operation(
            "Activate the disposable ICA",
            args.ica_storage,
            ica,
            "activate-issuer",
            "--certificate",
            original_root / "issued.pem",
            "--anchor",
            original_root / "ca.pem",
            "--anchor-fingerprint",
            trusted_root["ca_fingerprint_sha256"],
        )
        observed = self.inspect(
            "Inspect activated ICA",
            "overview",
            issuer,
            expected="Check the certificate and audit key pins and store them in the Lab registry.",
        )
        pins = {
            "fingerprint": observed["ca_certificate"]["fingerprint_sha256"],
            "audit_key_sha256": observed["audit"]["public_key_file_sha256"],
        }
        ica = self.enroll_pins(args.ica_storage, ica, pins, disk)
        active_ssh = ssh_active()
        self.issue_and_finalize(ica, issuer, original_root, active_ssh)

    def mount_for_finalize(self, entry, title, batch):
        if self.journal.done(title) or (
            self.journal.data["pending"] == title and (batch / "sealed").is_dir()
        ):
            return Path(entry["mount"]) / entry["ca"]
        return self.mounted(entry)

    def recover(self, disk):
        args, lab = self.args, self.lab
        if not args.archive or not args.retired_signer or not args.recovery_anchor:
            raise ValueError(
                "Recovery requires --archive, --recovery-anchor and --retired-signer"
            )
        entry = read_entry(args.recovery_storage, "ica", disk)
        checks = readiness.registry_checks(
            {"ica": entry}, disk, operator_uid=os.geteuid()
        )
        try:
            storage.require_locked(entry)
        except (OSError, ValueError) as error:
            checks.append(
                {
                    "name": "ICA volume lock state",
                    "status": "FAIL",
                    "detail": str(error),
                    "remediation": "Unmount normally and lock the registered volume before recovery.",
                }
            )
        else:
            checks.append(
                {
                    "name": "ICA volume lock state",
                    "status": "PASS",
                    "detail": "Registered encrypted volume is locked and unmounted",
                    "remediation": None,
                }
            )
        self.show_preflight(checks)
        lab.environment = entry["environment"]
        self.start_journal(disk, [entry])
        label = f"RECOVER {disk['serial']} {entry['environment']}"
        interactive.confirm(
            label,
            f"Recover onto disposable USB {args.device}; retired signer {args.retired_signer}.",
        )
        receipt_step = "Select independent recovery receipt"
        receipt = (
            self.journal.result(receipt_step)
            if self.journal.done(receipt_step)
            else finalize.latest_receipt(entry)
        )
        if not receipt or receipt["partition_uuid"] != args.retired_signer:
            raise ValueError(
                "Load the independently retained latest signed receipt before recovery"
            )
        if not self.journal.done(receipt_step):
            self.journal.finish(receipt_step, receipt)
        self.inspect(
            "Verify encrypted archive against the independent receipt",
            "verify-backup",
            args.archive,
            "--checkpoint",
            receipt["checkpoint"],
            expected="The recoverable archive matches the retained checkpoint and passes consistency checks.",
        )
        issuer = self.mount_for_finalize(
            entry,
            "Finalize recovered Lab signing and lock the replacement",
            lab.directory / "recovery-batch",
        )
        self.operation(
            "Restore the retired Lab signer onto the guarded replacement partition",
            args.recovery_storage,
            entry,
            "restore",
            args.archive,
            "--checkpoint",
            receipt["checkpoint"],
            "--retired-signer",
            args.retired_signer,
        )
        restored = self.inspect(
            "Inspect restored signing state",
            "verify-state",
            issuer,
            expected="The approved ICA identity, serial, CRL and audit continuation verify.",
        )
        if (
            restored["previous_checkpoint"] != receipt["checkpoint"]
            or restored["state"]["next_serial"] != receipt["serial"]
            or restored["state"]["next_crl"] != receipt["crlnumber"]
        ):
            raise ValueError(
                "Restored counters or audit continuation differ from the approved receipt"
            )
        key, csr = (
            lab.directory / "recovery-leaf.key",
            lab.directory / "recovery-leaf.csr",
        )
        command = [
            "openssl",
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:secp384r1",
            "-sha384",
            "-noenc",
            "-subj",
            "/CN=recovery.lab",
            "-out",
            str(csr),
            "-keyout",
            str(key),
        ]
        self.write_step(
            "Generate a fresh recovery CSR",
            command,
            lambda: run_csr(command),
            f"Write Lab service key {key} and public request {csr}.",
            "A new disposable request is available.",
        )
        new_leaf = self.operation(
            "Issue from the promoted Lab signer",
            args.recovery_storage,
            entry,
            "issue-leaf",
            "--csr",
            csr,
            "--san",
            "DNS:recovery.lab",
        )
        if new_leaf["serial"] != receipt["serial"]:
            raise ValueError("Promoted signer did not consume the expected next serial")
        batch = lab.directory / "recovery-batch"
        self.operation(
            "Finalize recovered Lab signing and lock the replacement",
            args.recovery_storage,
            entry,
            "finalize",
            "--batch",
            batch,
            "--serial",
            new_leaf["serial"],
        )
        released = batch / "release" / new_leaf["serial"]
        self.inspect(
            "Verify recovery leaf against independently retained original Root",
            "verify",
            released / "issued.pem",
            "--chain",
            released / "ca.pem",
            "--anchors",
            args.recovery_anchor,
            "--dns",
            "recovery.lab",
            expected="The original approved root validates a new leaf from the promoted Lab signer.",
        )
        lab.results.append(
            {
                "step": "Independent witness and second-machine identity",
                "result": "NOT TESTED",
            }
        )

    def issue_and_finalize(self, ica, issuer, original_root, active_ssh):
        lab, args = self.lab, self.args
        issued = []
        for name in ("first", "replacement"):
            csr = lab.directory / f"{name}.csr"
            key = lab.directory / f"{name}.key"
            command = [
                "openssl",
                "req",
                "-new",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:secp384r1",
                "-sha384",
                "-noenc",
                "-subj",
                "/CN=hub.lab",
                "-out",
                str(csr),
                "-keyout",
                str(key),
            ]
            self.write_step(
                f"Generate {name} service request",
                command,
                lambda command=command: run_csr(command),
                f"Create a disposable service key {key} and public CSR {csr}.",
                "A P-384 CSR is created.",
            )
            item = self.operation(
                f"Issue {name} leaf",
                args.ica_storage,
                ica,
                "issue-leaf",
                "--csr",
                csr,
                "--san",
                "DNS:hub.lab",
            )
            issued.append(item["serial"])
        lab.results.append(
            {
                "step": "ICA issuance with active outbound SSH",
                "result": "PASS" if active_ssh and ssh_active() else "NOT TESTED",
            }
        )
        self.operation(
            "Revoke the first leaf",
            args.ica_storage,
            ica,
            "revoke",
            issued[0],
            "--reason",
            "superseded",
        )
        self.operation("Generate a signed ICA CRL", args.ica_storage, ica, "crl")
        before = self.inspect(
            "Record committed ICA state before finalize",
            "verify-state",
            issuer,
            expected="Record the unchanged serial, CRL number and audit checkpoint.",
        )
        batch = lab.directory / "batch"
        cmd = ("finalize", "--batch", batch, "--serial", issued[1])
        result = self.operation(
            "Verify backup, lock ICA and release artifacts", args.ica_storage, ica, *cmd
        )
        retry = self.operation(
            "Repeat finalize without reopening the ICA", args.ica_storage, ica, *cmd
        )
        if any(
            result[key] != retry[key]
            for key in ("backup", "checkpoint", "archive", "release", "ica_lock")
        ):
            raise ValueError("Repeated finalize did not return the same release")
        require_locked(ica)
        archive = Path(result["archive"])
        verified = self.inspect(
            "Independently verify retained encrypted backup",
            "verify-backup",
            archive,
            "--checkpoint",
            result["checkpoint"],
            expected="Recover exact pre-finalize counters.",
        )
        if verified["state"] != before["state"]:
            raise ValueError("Finalize changed the committed signing state")
        leaf = batch / "release" / issued[1]
        self.inspect(
            "Verify released leaf against original Root trust",
            "verify",
            leaf / "issued.pem",
            "--chain",
            leaf / "ca.pem",
            "--anchors",
            original_root / "ca.pem",
            "--dns",
            "hub.lab",
            expected="The released leaf verifies for hub.lab using the separately exported original root.",
        )
        self.inspect(
            "Verify signed audit export",
            "verify-audit",
            batch / "release" / "audit",
            "--audit-key-sha256",
            ica["audit_key_sha256"],
            expected="Pinned audit key and journal verify.",
        )
        lab.evidence["external_transfer"] = result["external_transfer"]
        if args.backup_mount:
            outcome = self.operation(
                "Transfer encrypted backup to the approved mounted store",
                args.ica_storage,
                ica,
                "transfer-backup",
                "--batch",
                batch,
                "--destination-mount",
                args.backup_mount,
                "--destination",
                args.backup_mount / f"{lab.environment}.gpg",
            )
            lab.evidence["external_transfer"] = outcome["external_transfer"]
            if outcome["external_transfer"]["status"] != "completed":
                raise ValueError(
                    "External transfer failed; public release remains available"
                )
        else:
            lab.results.append(
                {"step": "Real external backup transfer", "result": "NOT TESTED"}
            )
        lab.results += [
            {"step": name, "result": "NOT TESTED"}
            for name in (
                "Destructive storage preparation",
                "Missing physical device and unlocked-but-unmounted fault injection",
                "Interrupted physical finalize and transfer",
                "Stale and divergent physical recovery",
                "Witnessed single-signer promotion on a second machine",
            )
        ]
