"""Production-operation qualification on disposable Lab state."""

import json
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from lib.pki import admin, finalize, state, storage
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
    command = [sys.executable, "-m", "pytest", "-q",
               str(SCRIPTS.parent / "tests" / "scripts" / "test_pki_production.py"),
               "--junitxml", str(report), "--basetemp", str(directory / "cases")]
    result = subprocess.run(command, cwd=SCRIPTS.parent, capture_output=True, check=False)
    state.write_new(directory / "pytest.log", result.stdout + result.stderr)
    checks = []
    if report.is_file():
        for case in ET.parse(report).iter("testcase"):
            status = "FAIL" if case.find("failure") is not None or case.find("error") is not None else (
                "NOT TESTED" if case.find("skipped") is not None else "PASS"
            )
            checks.append({"step": case.attrib["name"], "result": status})
    checks += [{"step": name, "result": "NOT TESTED"} for name in PHYSICAL_ONLY]
    if result.returncode or not any(item["result"] == "PASS" for item in checks):
        checks.append({"step": "Run simulated suite (see pytest.log)", "result": "FAIL"})
    workspaces = sorted(
        str(path.parent) for path in (directory / "cases").glob("*/lab/root/current") if not path.parents[2].is_symlink()
    )
    return checks, result.returncode == 0 and report.is_file(), {
        "test_log": str(directory / "pytest.log"),
        "junit": str(report),
        "lab_root_inspection": [f"{SCRIPTS / 'pki_inspect.py'} overview {path}" for path in workspaces],
    }


def usb_inventory(device):
    path = device.absolute()
    if path.parent != Path("/dev/disk/by-id") or not path.name.startswith("usb-"):
        raise ValueError("Select the whole USB disk by its /dev/disk/by-id/usb-* name")
    resolved = path.resolve(strict=True)
    data = json.loads(state.run(
        "lsblk", "--json", "--tree", "--paths", "--bytes",
        "--output", "NAME,PATH,TYPE,TRAN,MODEL,SERIAL,SIZE,MOUNTPOINTS,FSTYPE,PARTUUID", str(resolved),
    ))
    if len(data["blockdevices"]) != 1:
        raise ValueError("Could not identify one whole USB device")
    disk = data["blockdevices"][0]
    print(json.dumps({"selected_by_id": str(path), "resolved_path": str(resolved), "device": disk}, indent=2))
    if disk["type"] != "disk" or disk["tran"] != "usb" or not disk["serial"]:
        raise ValueError("Expected a USB disk with a stable serial")
    for item in (disk, *disk.get("children", [])):
        if any(item.get("mountpoints") or []) or (item is not disk and (
            item["type"] != "part" or item.get("children")
        )):
            raise ValueError("USB disk is in active use or has open device mappings; close them first")
        holders = Path("/sys/class/block") / Path(item["path"]).name / "holders"
        if not holders.is_dir() or any(holders.iterdir()):
            raise ValueError("USB disk or partition has active block-device holders")
    return disk


def read_entry(path, role, disk):
    entry = storage.registry(path, qualification=True)
    partitions = {row["partuuid"]: Path(row["path"]) for row in disk.get("children", [])}
    if (entry["role"] != role
            or (Path("/dev/disk/by-id") / entry["device_id"]).resolve(strict=True)
            != partitions.get(entry["partition_uuid"])):
        raise ValueError(f"{role} registry does not identify a partition of the selected Lab USB")
    return entry


def require_locked(entry):
    if (Path("/dev/mapper") / entry["mapper"]).exists() or any(
        item[3] == Path(entry["mount"]) for item in storage.mounts()
    ):
        raise ValueError(f"Close the {entry['role']} mapping and mount before continuing")


def ssh_active():
    try:
        # --processes limits the observation to established connections visible to this user.
        lines = state.run("ss", "-Htnp", "state", "established").decode()
    except (OSError, ValueError):
        return False
    return '("ssh",pid=' in lines


class USB:
    def __init__(self, lab, args):
        self.lab = lab
        self.args = args

    def operation(self, title, registry, entry, *args):
        path = Path(entry["mount"]) / entry["ca"]
        argv = ["--workspace", str(path), "--mode", "lab", "--qualify-storage",
                "--environment", entry["environment"], "--operator", self.lab.operator,
                "--storage", str(registry), *map(str, args)]
        return self.lab.step(
            title, [sys.executable, str(SCRIPTS / "pki" / "offline.py"), *argv],
            lambda: admin.execute(offline.parse(argv)),
            f"Use the qualified {entry['role']} mount at {entry['mount']} and Lab CA {entry['ca']}.",
            "The guarded command completes and records its result.",
        )

    def mounted(self, entry):
        workspace = Path(entry["mount"]) / entry["ca"]
        partition = Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
        print("  " + shlex.join(["udisksctl", "unlock", "--block-device", str(partition)]))
        print("  " + shlex.join(["sudo", "mount", "-t", "ext4", "-o", "rw,nodev,nosuid,noexec",
                                 f"/dev/mapper/{entry['mapper']}", entry["mount"]]))
        if input(f"Unlock and mount the Lab {entry['role']} at {entry['mount']}, then type ready: ") != "ready":
            raise InterruptedError("Operator stopped before the mount check")
        with storage.guarded(entry, workspace):
            pass
        self.lab.results.append({"step": f"Verify physical {entry['role']} mount", "result": "PASS"})
        self.lab.qualification_workspaces[entry["role"]] = str(workspace)
        return workspace

    def close(self, entry):
        storage.lock(entry)
        require_locked(entry)
        self.lab.results.append({"step": f"Unmount and lock physical {entry['role']}", "result": "PASS"})

    def run(self):
        lab, args = self.lab, self.args
        disk = usb_inventory(args.device)
        if args.inspect_only:
            lab.results.append({"step": "Read-only physical media identification", "result": "PASS"})
            return
        if args.recovery_storage:
            self.recover(disk)
            return
        if not args.root_storage or not args.ica_storage:
            raise ValueError("Supply both approved Lab registries or use --inspect-only")
        root = read_entry(args.root_storage, "root", disk)
        ica = read_entry(args.ica_storage, "ica", disk)
        if root["environment"] != ica["environment"]:
            raise ValueError("Root and ICA must belong to the same Lab environment")
        if any(root[field] == ica[field] for field in (
            "partition_uuid", "luks_uuid", "filesystem_uuid", "mapper", "label", "mount",
        )):
            raise ValueError("Root and ICA must use distinct encrypted partitions")
        label = f"QUALIFY {disk['serial']} {root['environment']}"
        if input(f"Confirm dedicated disposable media by typing {label}: ") != label:
            raise InterruptedError("Media confirmation declined")
        lab.environment = root["environment"]
        require_locked(root)
        require_locked(ica)
        # Probe the guard before unlocking. No command that writes CA state is attempted.
        for entry in (root, ica):
            workspace = Path(entry["mount"]) / entry["ca"]
            try:
                with storage.guarded(entry, workspace):
                    pass
            except (OSError, ValueError):
                if workspace.exists():
                    raise ValueError("Unexpected CA workspace visible behind a locked mount") from None
                lab.results.append({"step": f"Reject locked {entry['role']} and check host path", "result": "PASS"})
            else:
                raise ValueError("Locked storage was accepted")

        issuer = self.mounted(ica)
        wrong_partition = ica | {"partition_uuid": root["partition_uuid"]}
        try:
            with storage.guarded(wrong_partition, issuer):
                pass
        except ValueError:
            if issuer.exists():
                raise ValueError("Unexpected CA workspace during mismatched partition check") from None
            lab.results.append({"step": "Reject a mismatched physical partition without writing", "result": "PASS"})
        else:
            raise ValueError("Storage guard accepted a mismatched physical partition")
        self.operation("Initialize a disposable ICA request", args.ica_storage, ica, "init-issuer", "--ca", ica["ca"])
        request = lab.directory / "ica-request"
        self.operation("Export the public ICA request", args.ica_storage, ica, "export", request)
        self.close(ica)

        print("Disconnect the network and bring down every non-loopback interface before mounting Root.")
        root_workspace = self.mounted(root)
        self.operation("Initialize the disposable offline Root", args.root_storage, root, "init-root", "--ca", root["ca"])
        trusted_root = lab.inspect("Verify original Root state", "verify-state", root_workspace,
                                   expected="The original Lab root and audit state verify.")
        signed = self.operation("Sign the disposable ICA", args.root_storage, root, "issue-ica",
                                "--name", ica["ca"], "--csr", request / "request.pem")
        original_root = lab.directory / "original-root"
        self.operation("Export original trust anchor and ICA", args.root_storage, root,
                       "export", original_root, "--serial", signed["serial"])
        self.close(root)

        print("Root is closed. You may reconnect networking and open your approved outbound SSH session.")
        issuer = self.mounted(ica)
        require_locked(root)
        self.operation("Activate the disposable ICA", args.ica_storage, ica, "activate-issuer",
                       "--certificate", original_root / "issued.pem", "--anchor", original_root / "ca.pem",
                       "--anchor-fingerprint", trusted_root["ca_fingerprint_sha256"])
        observed = lab.inspect("Inspect activated ICA", "overview", issuer,
                               expected="Check the certificate and audit key pins and store them in the Lab registry.")
        pins = {"fingerprint": observed["ca_certificate"]["fingerprint_sha256"],
                "audit_key_sha256": observed["audit"]["public_key_file_sha256"]}
        print(f"Add these witnessed values to {args.ica_storage}, then continue.\n{json.dumps(pins, indent=2)}")
        if input("Type ready after the custodian has updated the Lab registry: ") != "ready":
            raise InterruptedError("Operator stopped before pinning the ICA")
        updated = read_entry(args.ica_storage, "ica", disk)
        if any(updated.get(name) != value for name, value in (ica | pins).items()):
            raise ValueError("ICA registry differs from the original registry plus the witnessed pins")
        ica = updated
        active_ssh = ssh_active()
        self.issue_and_finalize(ica, issuer, original_root, active_ssh)

    def recover(self, disk):
        args, lab = self.args, self.lab
        if not args.archive or not args.retired_signer or not args.recovery_anchor:
            raise ValueError("Recovery requires --archive, --recovery-anchor and --retired-signer")
        entry = read_entry(args.recovery_storage, "ica", disk)
        lab.environment = entry["environment"]
        label = f"RECOVER {disk['serial']} {entry['environment']}"
        if input(f"Confirm disposable recovery media and retired signer by typing {label}: ") != label:
            raise InterruptedError("Recovery declined")
        receipt = finalize.latest_receipt(entry)
        if not receipt or receipt["partition_uuid"] != args.retired_signer:
            raise ValueError("Load the independently retained latest signed receipt before recovery")
        lab.inspect("Verify encrypted archive against the independent receipt", "verify-backup",
                    args.archive, "--checkpoint", receipt["checkpoint"],
                    expected="The recoverable archive matches the retained checkpoint and passes consistency checks.")
        issuer = self.mounted(entry)
        self.operation("Restore the retired Lab signer onto the guarded replacement partition",
                       args.recovery_storage, entry, "restore", args.archive,
                       "--checkpoint", receipt["checkpoint"], "--retired-signer", args.retired_signer)
        restored = lab.inspect("Inspect restored signing state", "verify-state", issuer,
                               expected="The approved ICA identity, serial, CRL and audit continuation verify.")
        if (restored["previous_checkpoint"] != receipt["checkpoint"]
                or restored["state"]["next_serial"] != receipt["serial"]
                or restored["state"]["next_crl"] != receipt["crlnumber"]):
            raise ValueError("Restored counters or audit continuation differ from the approved receipt")
        key, csr = lab.directory / "recovery-leaf.key", lab.directory / "recovery-leaf.csr"
        command = ["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:secp384r1",
                   "-sha384", "-noenc", "-subj", "/CN=recovery.lab", "-out", str(csr), "-keyout", str(key)]
        lab.step("Generate a fresh recovery CSR", command, lambda: state.run(*command),
                 f"Write Lab service key {key} and public request {csr}.", "A new disposable request is available.")
        new_leaf = self.operation("Issue from the promoted Lab signer", args.recovery_storage, entry,
                                  "issue-leaf", "--csr", csr, "--san", "DNS:recovery.lab")
        if new_leaf["serial"] != receipt["serial"]:
            raise ValueError("Promoted signer did not consume the expected next serial")
        batch = lab.directory / "recovery-batch"
        self.operation("Finalize recovered Lab signing and lock the replacement", args.recovery_storage, entry,
                       "finalize", "--batch", batch, "--serial", new_leaf["serial"])
        released = batch / "release" / new_leaf["serial"]
        lab.inspect("Verify recovery leaf against independently retained original Root", "verify",
                    released / "issued.pem", "--chain", released / "ca.pem",
                    "--anchors", args.recovery_anchor, "--dns", "recovery.lab",
                    expected="The original approved root validates a new leaf from the promoted Lab signer.")
        lab.results.append({"step": "Independent witness and second-machine identity", "result": "NOT TESTED"})

    def issue_and_finalize(self, ica, issuer, original_root, active_ssh):
        lab, args = self.lab, self.args
        issued = []
        for name in ("first", "replacement"):
            csr = lab.directory / f"{name}.csr"
            key = lab.directory / f"{name}.key"
            command = ["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:secp384r1",
                       "-sha384", "-noenc", "-subj", "/CN=hub.lab", "-out", str(csr), "-keyout", str(key)]
            lab.step(f"Generate {name} service request", command, lambda command=command: state.run(*command),
                     f"Create a disposable service key {key} and public CSR {csr}.", "A P-384 CSR is created.")
            item = self.operation(f"Issue {name} leaf", args.ica_storage, ica, "issue-leaf",
                                  "--csr", csr, "--san", "DNS:hub.lab")
            issued.append(item["serial"])
        lab.results.append({"step": "ICA issuance with active outbound SSH",
                            "result": "PASS" if active_ssh and ssh_active() else "NOT TESTED"})
        self.operation("Revoke the first leaf", args.ica_storage, ica,
                       "revoke", issued[0], "--reason", "superseded")
        self.operation("Generate a signed ICA CRL", args.ica_storage, ica, "crl")
        before = lab.inspect("Record committed ICA state before finalize", "verify-state", issuer,
                             expected="Record the unchanged serial, CRL number and audit checkpoint.")
        batch = lab.directory / "batch"
        cmd = ("finalize", "--batch", batch, "--serial", issued[1])
        result = self.operation("Verify backup, lock ICA and release artifacts", args.ica_storage, ica, *cmd)
        retry = self.operation("Repeat finalize without reopening the ICA", args.ica_storage, ica, *cmd)
        if result != retry:
            raise ValueError("Repeated finalize did not return the same release")
        require_locked(ica)
        archive = Path(result["archive"])
        verified = lab.inspect("Independently verify retained encrypted backup", "verify-backup", archive,
                               "--checkpoint", result["checkpoint"], expected="Recover exact pre-finalize counters.")
        if verified["state"] != before["state"]:
            raise ValueError("Finalize changed the committed signing state")
        leaf = batch / "release" / issued[1]
        lab.inspect("Verify released leaf against original Root trust", "verify", leaf / "issued.pem",
                    "--chain", leaf / "ca.pem", "--anchors", original_root / "ca.pem", "--dns", "hub.lab",
                    expected="The released leaf verifies for hub.lab using the separately exported original root.")
        lab.inspect("Verify signed audit export", "verify-audit", batch / "release" / "audit",
                    "--audit-key-sha256", ica["audit_key_sha256"], expected="Pinned audit key and journal verify.")
        lab.evidence["external_transfer"] = result["external_transfer"]
        if args.backup_mount:
            outcome = self.operation("Transfer encrypted backup to the approved mounted store", args.ica_storage,
                                     ica, "transfer-backup", "--batch", batch,
                                     "--destination-mount", args.backup_mount,
                                     "--destination", args.backup_mount / f"{lab.environment}.gpg")
            lab.evidence["external_transfer"] = outcome["external_transfer"]
            if outcome["external_transfer"]["status"] != "completed":
                raise ValueError("External transfer failed; public release remains available")
        else:
            lab.results.append({"step": "Real external backup transfer", "result": "NOT TESTED"})
        lab.results += [{"step": name, "result": "NOT TESTED"} for name in (
            "Destructive storage preparation", "Missing physical device and unlocked-but-unmounted fault injection",
            "Interrupted physical finalize and transfer", "Stale and divergent physical recovery",
            "Witnessed single-signer promotion on a second machine",
        )]
