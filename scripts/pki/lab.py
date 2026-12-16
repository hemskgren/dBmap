#!/usr/bin/env python3
"""Run the disposable dBmap PKI Lab in automated or guided mode."""

import argparse
import getpass
import os
import shlex
import stat
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pki_inspect
from lib.pki import admin, ca, interactive, presentation, recovery, state
from pki import offline, qualification

SCRIPTS = Path(__file__).resolve().parents[1]


def persistent_workspace():
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    if not base.is_absolute():
        raise ValueError("XDG_STATE_HOME must be an absolute path")
    parent = base / "dbmap" / "pki-qualification"
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if parent.resolve() != parent:
        raise ValueError("Qualification state directory must not contain symlinks")
    info = parent.stat(follow_symlinks=False)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError(
            "Qualification state directory must be owned by the operator and mode 0700"
        )
    label = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S")
    directory = Path(tempfile.mkdtemp(prefix=f"run-{label}-", dir=parent))
    state.private_workspace(directory)
    state.require_private_directory(directory)
    return directory


def brief_inspection(value):
    if not isinstance(value, dict):
        return list(presentation.human_lines(value))
    lines = []
    if "ca_certificate" in value:
        identity = value
        lines.append(
            f"CA identity  {identity.get('ca', 'Unavailable')} "
            f"({identity.get('role', 'Unavailable')}, {identity.get('environment', 'Unavailable')})"
        )
        certificate = identity["ca_certificate"]
        lines.append(
            f"Certificate SHA-256  {certificate.get('fingerprint_sha256', 'Unavailable')}"
        )
        audit = identity.get("audit", {})
        if "sequence" in audit:
            lines.append(f"Audit sequence  {audit['sequence']}")
        if "public_key_file_sha256" in audit:
            lines.append(f"Audit key SHA-256  {audit['public_key_file_sha256']}")
        inventory = identity.get("inventory", {})
        if "total" in inventory:
            lines.append(
                f"Issued certificates  {inventory['total']}; revoked {inventory.get('revoked', 0)}"
            )
        return lines
    state_summary = value.get("state")
    if isinstance(state_summary, dict):
        lines.append(
            f"Verification  {'PASS' if value.get('checkpoint') else 'complete'}"
        )
        if value.get("ca_fingerprint_sha256"):
            lines.append(f"Certificate SHA-256  {value['ca_fingerprint_sha256']}")
        for key, label in (
            ("sequence", "Audit sequence"),
            ("checkpoint", "Audit checkpoint"),
            ("previous_checkpoint", "Previous checkpoint"),
        ):
            if value.get(key):
                lines.append(f"{label}  {value[key]}")
        for key, label in (
            ("next_serial", "Next certificate serial"),
            ("next_crl", "Next CRL number"),
        ):
            if state_summary.get(key):
                lines.append(f"{label}  {state_summary[key]}")
        return lines
    for key, label in (
        ("verified", "Verified"),
        ("sequence", "Audit sequence"),
        ("checkpoint", "Audit checkpoint"),
        ("serial", "Serial"),
        ("next_serial", "Next certificate serial"),
        ("next_crl", "Next CRL number"),
    ):
        if key in value and value[key] not in (None, ""):
            lines.append(f"{label}  {presentation.human_value(value[key])}")
    return lines or list(presentation.human_lines(value))


class Lab:
    def __init__(self, directory, guided, operator):
        self.directory = directory
        self.guided = guided
        self.operator = state.identifier(operator)
        self.environment = f"lab-{uuid.uuid4().hex[:12]}"
        self.results = []
        self.evidence = {}
        self.qualification_workspaces = {}
        self.passphrase = None
        self.details = False

    def step(self, title, command, action, effects, expected, *, confirm_step=True):
        if self.guided:
            print(f"\n{title}")
            if self.details:
                print(f"  Command  {shlex.join(command)}")
                print(f"  Effects  {effects}")
                print(f"  Expect   {expected}")
            else:
                print(f"  Next     {effects}")
                print(f"  Expect   {expected}")
            if confirm_step:
                interactive.proceed(
                    "Run this step? Type yes (or y) or press Enter to stop (input hidden): "
                )
        try:
            result = action()
        except (ValueError, OSError, KeyError):
            self.results.append({"step": title, "result": "FAIL"})
            print(f"FAIL  {title}", flush=True)
            raise
        entry = {"step": title, "result": "PASS"}
        if isinstance(result, dict) and "error_code" in result:
            entry["x509_error"] = result["error_code"]
        self.results.append(entry)
        evidence = (
            f" (X.509 error {entry['x509_error']})" if "x509_error" in entry else ""
        )
        print(f"PASS  {title}{evidence}", flush=True)
        return result

    def admin(self, title, workspace, *args, effects, expected):
        argv = [
            "--workspace",
            str(workspace),
            "--mode",
            "lab",
            "--environment",
            self.environment,
            "--operator",
            self.operator,
            *map(str, args),
        ]
        return self.step(
            title,
            [sys.executable, str(SCRIPTS / "pki" / "offline.py"), *argv],
            lambda: admin.execute(offline.parse(argv), lab_passphrase=self.passphrase),
            effects,
            expected,
        )

    def inspect(self, title, *args, expected, rejection=None):
        argv = list(map(str, args))

        def check():
            try:
                result = pki_inspect.execute(
                    pki_inspect.parse(argv), backup_passphrase=self.passphrase
                )
            except ca.VerificationError as error:
                if rejection is not None and rejection in error.codes:
                    return {"rejected": True, "error_code": rejection}
                raise
            if rejection is not None:
                raise ValueError(
                    f"Expected certificate rejection with X.509 error {rejection}"
                )
            if argv[0] in {
                "verify-state",
                "verify-backup",
                "certificate",
                "csr",
                "crl",
            }:
                self.evidence[title] = result
            if self.guided:
                if self.details:
                    lines = presentation.human_lines(result, details=True)
                else:
                    lines = brief_inspection(result)
                print("\n".join(lines))
            return result

        return self.step(
            title,
            [sys.executable, str(SCRIPTS / "pki_inspect.py"), *argv],
            check,
            "Read only. CA state is unchanged.",
            expected,
        )

    def verify(
        self, title, export, *, crls=None, dns="hub.lab", rejection=None, at=None
    ):
        args = [
            "verify",
            export / "issued.pem",
            "--anchors",
            export / "anchors.pem",
            "--chain",
            export / "ca.pem",
            "--dns",
            dns,
        ]
        if crls:
            args += ["--crls", crls]
        if at is not None:
            args += ["--at", at]
        return self.inspect(
            title,
            *args,
            rejection=rejection,
            expected="The server chain verifies."
            if rejection is None
            else f"OpenSSL rejects the chain with X.509 error {rejection}.",
        )

    def public_export(self, workspace, output, serial=None):
        serial_args = [] if serial is None else ["--serial", serial]
        self.admin(
            f"Export public material to {output.name}",
            workspace,
            "export",
            output,
            *serial_args,
            effects=f"Write public certificate material to {output}. Update the workspace audit journal.",
            expected="The export contains public artifacts only.",
        )

    def pause(self, *workspaces):
        if not self.guided:
            return
        for workspace in workspaces:
            layout = pki_inspect.execute(pki_inspect.parse(["layout", str(workspace)]))
            print(f"\n{layout['ca']} ({layout['environment']}) — {layout['workspace']}")
            for item in layout["artifacts"]:
                print(f"  {item['classification']:10} {item['mode']} {item['path']}")
            print(
                f"  Inspect inventory  {shlex.join([sys.executable, str(SCRIPTS / 'pki_inspect.py'), 'issued', str(workspace)])}"
            )
        interactive.proceed(
            "Press Enter after inspecting, or type stop to exit (input hidden): ",
            answer="",
        )

    def run(self):
        directory = self.directory
        lab = directory / "pki"
        root, old, new = lab / "root", lab / "issuer", directory / "replacement-issuer"
        host = directory / "service"
        old_public, new_public = (
            directory / "original-public",
            directory / "replacement-public",
        )
        request = host / "server.csr"

        self.admin(
            "Initialize an isolated root and issuer",
            lab,
            "lab-init",
            effects=f"Create independent private keys, CA databases and audit journals under {root} and {old}.",
            expected="dBmap-root-ca-1 signs dBmap-ica-1-1. No production CA paths are used.",
        )
        root_info = self.inspect(
            "Verify root state",
            "verify-state",
            root,
            expected="Root key, certificate, serial state and audit chain agree.",
        )
        self.inspect(
            "Verify issuing CA state",
            "verify-state",
            old,
            expected="ICA certificate links to the Lab root and matches its private key.",
        )
        self.pause(root, old)

        key = host / "server.key"
        argv = [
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
            "-keyout",
            str(key),
            "-out",
            str(request),
        ]

        def make_request():
            host.mkdir()
            state.run(*argv)
            ca.csr_key(ca.one_pem(request, "CERTIFICATE REQUEST"), "leaf")

        self.step(
            "Generate and verify a service CSR",
            argv,
            make_request,
            f"Write private service key {key} and public CSR {request}.",
            "A signed P-384 CSR is available without exporting the service key.",
        )
        service_csr = self.inspect(
            "Verify the service CSR cryptographic policy",
            "csr",
            request,
            expected="The CSR self-signature uses ECDSA with SHA-384 and its key uses P-384.",
        )
        original = self.admin(
            "Issue a server certificate",
            old,
            "issue-leaf",
            "--csr",
            request,
            "--san",
            "DNS:hub.lab",
            effects=f"Read {request}. Add a public leaf, consume a serial and audit issuance in {old}.",
            expected="ICA 1-1 signs a seven-day server certificate for hub.lab.",
        )
        self.public_export(old, old_public, original["serial"])
        self.verify("Verify the original server chain", old_public)
        original_leaf = self.inspect(
            "Verify original leaf cryptographic policy",
            "certificate",
            old_public / "issued.pem",
            "--profile",
            "leaf",
            expected="P-384 leaf key and ECDSA with SHA-384 certificate signature.",
        )
        if original_leaf["spki_sha256"] != service_csr["spki_sha256"]:
            raise ValueError("Original leaf key differs from the verified CSR")

        self.verify(
            "Reject the wrong hostname", old_public, dns="other.lab", rejection=62
        )
        expiry = (
            int(datetime.fromisoformat(original["certificate"]["notAfter"]).timestamp())
            + 1
        )
        self.verify(
            "Reject the expired leaf at a simulated future time",
            old_public,
            at=expiry,
            rejection=10,
        )
        self.pause(old)

        csr_export = directory / "replacement-request"
        root_export = directory / "replacement-ca"
        self.admin(
            "Generate a replacement ICA key and CSR",
            new,
            "init-issuer",
            "--ca",
            "dBmap-ica-1-2",
            effects=f"Create private issuer key, public CSR and new CA state in {new}.",
            expected="The new issuer has independent state and has not yet been activated.",
        )
        self.public_export(new, csr_export)
        signed = self.admin(
            "Sign the replacement ICA under the original root",
            root,
            "issue-ica",
            "--name",
            "dBmap-ica-1-2",
            "--csr",
            csr_export / "request.pem",
            "--days",
            14,
            effects=f"Read exported CSR and consume a root serial in {root}.",
            expected="Root generation 1 signs ICA 1-2.",
        )
        self.public_export(root, root_export, signed["serial"])
        self.admin(
            "Activate the replacement ICA",
            new,
            "activate-issuer",
            "--certificate",
            root_export / "issued.pem",
            "--anchor",
            root_export / "ca.pem",
            "--anchor-fingerprint",
            root_info["ca_fingerprint_sha256"],
            effects=f"Install only the verified public ICA/root certificates into {new}.",
            expected="The new ICA certificate matches its private key and independently checked root fingerprint.",
        )
        replacement = self.admin(
            "Reissue the service under the replacement ICA",
            new,
            "issue-leaf",
            "--csr",
            request,
            "--san",
            "DNS:hub.lab",
            effects=f"Write a new public leaf and index entry in {new}; retain the service key in {host}.",
            expected="ICA 1-2 signs for the same service and still chains to root generation 1.",
        )
        self.public_export(new, new_public, replacement["serial"])
        if (old_public / "anchors.pem").read_bytes() != (
            new_public / "anchors.pem"
        ).read_bytes():
            raise ValueError("The replacement chain changed the client root")
        self.verify(
            "Verify the replacement chain against the unchanged root", new_public
        )
        replacement_leaf = self.inspect(
            "Verify replacement leaf cryptographic policy",
            "certificate",
            new_public / "issued.pem",
            "--profile",
            "leaf",
            expected="P-384 leaf key and ECDSA with SHA-384 certificate signature.",
        )
        if replacement_leaf["spki_sha256"] != service_csr["spki_sha256"]:
            raise ValueError("Replacement leaf key differs from the verified CSR")
        self.pause(root, new)

        self.admin(
            "Revoke the original ICA",
            root,
            "revoke",
            "02",
            "--reason",
            "CACompromise",
            effects=f"Mark ICA 1-1 revoked in {root}'s index and record the reason in audit.",
            expected="The root marks the original issuer revoked. Consumer behavior is verified separately.",
        )
        revoked = self.inspect(
            "Inspect the root's revocation inventory",
            "revoked",
            root,
            expected="The original ICA is in the root revocation index.",
        )
        if not any(row["serial"] == "02" for row in revoked):
            raise ValueError("Original ICA missing from revocation inventory")
        crl_exports = []
        for workspace in (root, old, new):
            crl_dir = directory / f"{workspace.name}-crl-public"
            self.admin(
                f"Generate the {workspace.name} CRL",
                workspace,
                "crl",
                effects=f"Write a signed public CRL in {workspace} and update its CRL counter and audit.",
                expected="OpenSSL can enforce the chain's revocation state with the exported CRLs.",
            )
            self.public_export(workspace, crl_dir)
            crl_exports.append(crl_dir / "crl.pem")
            self.inspect(
                f"Verify {workspace.name} CRL cryptographic policy",
                "crl",
                crl_dir / "crl.pem",
                "--issuer",
                crl_dir / "ca.pem",
                expected="Signature verifies with the issuing CA and uses ECDSA with SHA-384.",
            )
        crls = directory / "crls.pem"
        self.step(
            "Assemble the verifier's public CRL bundle",
            ["cat", *map(str, crl_exports), ">", str(crls)],
            lambda: state.write_new(
                crls, b"".join(item.read_bytes() for item in crl_exports)
            ),
            f"Read public CRLs and write {crls}. No CA state changes.",
            "The verifier can check both issuers.",
        )
        self.verify(
            "Show the original chain still verifies without CRL enforcement", old_public
        )
        self.verify(
            "Reject the revoked ICA with CRL enforcement",
            old_public,
            crls=crls,
            rejection=23,
        )
        self.verify(
            "Accept the healthy sibling ICA with CRL enforcement", new_public, crls=crls
        )
        self.pause(root)

        print(
            "Choose a Lab backup passphrase. Retain it separately if you want to inspect either archive later."
        )
        self.passphrase = recovery.password(True)
        restored_issuer = self.recover(new, "replacement-backup", "restored-issuer")
        self.verify_audit_export(restored_issuer)

        recovered = self.recover(root, "root-backup", "recovered-root")
        recovery_issuer = directory / "recovery-issuer"
        recovery_request = directory / "recovery-request"
        recovery_public = directory / "recovered-root-public"
        self.admin(
            "Prepare a fresh ICA for the recovered root",
            recovery_issuer,
            "init-issuer",
            "--ca",
            "dBmap-ica-1-3",
            effects=f"Create independent private ICA state in {recovery_issuer}.",
            expected="A new P-384 ICA key and SHA-384 CSR are ready for signing.",
        )
        self.public_export(recovery_issuer, recovery_request)
        signed = self.admin(
            "Issue a new ICA using only the recovered Lab root",
            recovered,
            "issue-ica",
            "--name",
            "dBmap-ica-1-3",
            "--csr",
            recovery_request / "request.pem",
            "--days",
            14,
            effects=f"Consume the next serial and append issuance audit in {recovered}. "
            f"The original root at {root} is no longer used for signing in this exercise.",
            expected="The recovered root signs a fresh ICA using the restored serial counter.",
        )
        if (
            signed["serial"]
            != self.evidence["Verify restored root-backup CA state"]["state"][
                "next_serial"
            ]
        ):
            raise ValueError("Recovered root did not use the preserved next serial")
        self.public_export(recovered, recovery_public, signed["serial"])
        self.inspect(
            "Verify the newly issued ICA cryptographic policy",
            "certificate",
            recovery_public / "issued.pem",
            "--profile",
            "ica",
            expected="P-384 ICA key with an ECDSA with SHA-384 certificate signature.",
        )
        self.inspect(
            "Verify the new ICA against the independently exported original root",
            "verify",
            recovery_public / "issued.pem",
            "--anchors",
            root_export / "ca.pem",
            expected="The new ICA chains to the original trust anchor kept outside the backup.",
        )
        self.pause(recovered)

    def recover(self, issuer, label, destination):
        archive = self.directory / f"{label}.gpg"
        restored = self.directory / destination
        original = self.inspect(
            f"Verify source {label} CA state",
            "verify-state",
            issuer,
            expected="CA key, CSR, certificate, issuance, revocation and CRL state agree.",
        )
        backup = self.admin(
            f"Back up {label} CA state",
            issuer,
            "backup",
            archive,
            effects=f"Read sensitive issuer state, audit the backup and write encrypted archive {archive}.",
            expected="An encrypted backup and an independent checkpoint to record.",
        )
        checkpoint = backup["checkpoint"]
        checkpoint_file = (
            "backup-checkpoint.txt"
            if label == "replacement-backup"
            else f"{label}-checkpoint.txt"
        )
        state.write_new(self.directory / checkpoint_file, (checkpoint + "\n").encode())
        checked_backup = self.inspect(
            f"Verify encrypted {label} archive",
            "verify-backup",
            archive,
            "--checkpoint",
            checkpoint,
            expected="Verify encrypted archive integrity and match the independently recorded checkpoint.",
        )
        self.admin(
            f"Restore {label} into a separate workspace",
            restored,
            "restore",
            archive,
            "--checkpoint",
            checkpoint,
            effects=f"Decrypt {archive} into restricted offline state at {restored}.",
            expected="The restore starts an audit continuation of the verified backup.",
        )
        check = self.inspect(
            f"Verify restored {label} CA state",
            "verify-state",
            restored,
            expected="Restored keys, certificate, serials, CRL and audit chain agree.",
        )
        if (
            check["state"] != checked_backup["state"]
            or check["state"] != original["state"]
            or check["previous_checkpoint"] != checkpoint
            or check["sequence"] != backup["sequence"] + 1
        ):
            raise ValueError(
                "Restored CA identity, signing state or audit continuity differs from the backup"
            )
        return restored

    def verify_audit_export(self, restored):
        audit = self.directory / "audit-export"
        key = next(
            item
            for item in pki_inspect.execute(
                pki_inspect.parse(
                    ["layout", str(restored)],
                )
            )["artifacts"]
            if item["purpose"] == "Audit verification key"
        )
        signer = state.digest(Path(key["path"]).read_bytes())
        self.admin(
            "Export the signed audit journal",
            restored,
            "export-audit",
            audit,
            effects=f"Write restricted audit events, a signed manifest and a public verification key under {audit}.",
            expected="The dedicated audit key signs the export manifest.",
        )
        self.inspect(
            "Verify the audit export with the pre-recorded signer",
            "verify-audit",
            audit,
            "--audit-key-sha256",
            signer,
            expected="The signature, journal hash, sequence and checkpoint all verify.",
        )
        self.pause(restored)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "workflow",
        choices=("automated", "guided", "production-simulated", "production-usb"),
    )
    parser.add_argument(
        "--workspace", type=Path, help="new directory outside the repository"
    )
    parser.add_argument("--operator", default=getpass.getuser())
    parser.add_argument(
        "--resume",
        action="store_true",
        help="resume an existing physical qualification workspace",
    )
    parser.add_argument(
        "--device",
        type=Path,
        help="whole dedicated USB disk selected by /dev/disk/by-id",
    )
    parser.add_argument(
        "--inspect-only",
        action="store_true",
        help="identify physical test media without opening it",
    )
    parser.add_argument("--root-storage", type=Path, help="approved test Root registry")
    parser.add_argument("--ica-storage", type=Path, help="approved test ICA registry")
    parser.add_argument(
        "--backup-mount",
        type=Path,
        help="optional authorized external test backup mount",
    )
    parser.add_argument(
        "--recovery-storage", type=Path, help="approved replacement test ICA registry"
    )
    parser.add_argument(
        "--archive",
        type=Path,
        help="independently delivered encrypted Lab recovery archive",
    )
    parser.add_argument(
        "--recovery-anchor",
        type=Path,
        help="independently retained original Lab root PEM",
    )
    parser.add_argument(
        "--retired-signer",
        help="retired Lab partition UUID from the independent receipt",
    )
    presentation.options(parser)
    args = parser.parse_args()
    os.umask(0o077)
    result_stream = sys.stdout
    if args.output == "json":
        sys.stdout = sys.stderr
    lab = None
    status = 0
    try:
        state.identifier(args.operator)
        guided = args.workflow == "guided" or (
            args.workflow == "production-usb" and not args.inspect_only
        )
        if args.workflow == "production-usb" and not args.device:
            raise ValueError("Physical qualification requires an explicit --device")
        if guided and not sys.stdin.isatty():
            raise ValueError(
                "Guided and physical qualification require an interactive terminal"
            )
        if args.resume and (
            args.workflow != "production-usb" or not args.workspace or args.inspect_only
        ):
            raise ValueError(
                "--resume requires production-usb and an existing --workspace"
            )
        if args.workspace:
            directory = state.private_workspace(args.workspace)
            if any((parent / "current").exists() for parent in directory.parents):
                raise ValueError(
                    "Lab workspace cannot be nested inside existing CA state"
                )
            if args.resume:
                state.require_private_directory(directory)
                if not (directory / "qualification-state.json").is_file():
                    raise ValueError(
                        "This workspace has no physical qualification journal"
                    )
            else:
                directory.mkdir(mode=0o700)
                state.require_private_directory(directory)
        else:
            directory = persistent_workspace()
        lab = Lab(directory, guided, args.operator)
        lab.details = args.output == "details"
        print(f"Lab workspace  {directory}", flush=True)
        if args.workflow == "production-simulated":
            lab.results, passed, lab.evidence = qualification.simulated(directory)
            status = 0 if passed else 1
            for check in lab.results:
                print(f"{check['result']}  {check['step']}")
        elif args.workflow == "production-usb":
            with state.locked(directory, True):
                usb = qualification.USB(lab, args)
                try:
                    usb.run()
                except BaseException:
                    usb.cleanup()
                    raise
        else:
            lab.run()
    except (ValueError, OSError, KeyError, EOFError, KeyboardInterrupt) as error:
        cancelled = isinstance(
            error,
            (InterruptedError, KeyboardInterrupt, EOFError, interactive.Cancelled),
        )
        detail = (
            "Operator cancelled"
            if isinstance(error, (EOFError, KeyboardInterrupt))
            else str(error)
        )
        print(f"Lab stopped: {detail}", file=sys.stderr)
        status = 1
        if lab and args.workflow == "production-usb" and not cancelled:
            lab.results.append({"step": str(error), "result": "FAIL"})
    if lab:
        outcome = (
            "PASS"
            if status == 0
            else (
                "FAIL"
                if any(step["result"] == "FAIL" for step in lab.results)
                else "STOPPED"
            )
        )
        if args.workflow == "production-usb" and (status or args.inspect_only):
            lab.results.append(
                {
                    "step": "Remaining physical qualification steps",
                    "result": "NOT TESTED",
                }
            )
        summary = {
            "result": outcome,
            "workflow": args.workflow,
            "workspace": str(lab.directory),
            "environment": lab.environment,
            "steps": lab.results,
            "verification_evidence": lab.evidence,
            "retained": sorted(str(path) for path in lab.directory.iterdir()),
        }
        summary["ca_workspaces"] = {
            label: str(lab.directory / path)
            for label, path in (
                ("root", "pki/root"),
                ("original_issuer", "pki/issuer"),
                ("replacement_issuer", "replacement-issuer"),
                ("restored_issuer", "restored-issuer"),
                ("recovered_root", "recovered-root"),
                ("recovery_issuer", "recovery-issuer"),
            )
            if (lab.directory / path / "current").is_file()
        }
        summary["ca_workspaces"].update(lab.qualification_workspaces)
        result_path = lab.directory / "result.json"
        if args.resume:
            state.replace_json(result_path, summary)
        else:
            state.write_new(result_path, state.encode(summary))
        print(
            f"{summary['result']}  {sum(step['result'] == 'PASS' for step in lab.results)} passed steps. "
            f"Retained workspace and artifacts in {lab.directory}. Summary  {result_path}"
        )
        if args.output == "details":
            for path in summary["retained"]:
                print(f"  {path}")
            if args.workflow == "production-usb":
                for check in lab.results:
                    if check["result"] == "NOT TESTED":
                        print(f"NOT TESTED  {check['step']}")
            if summary["ca_workspaces"]:
                print("CA workspaces for pki_inspect.py")
                for label, path in summary["ca_workspaces"].items():
                    print(f"  {label.replace('_', ' ')}  {path}")
            for command in lab.evidence.get("lab_root_inspection", []):
                print(f"  {command}")
        else:
            print(
                "Next  Inspect result.json and verify required artifacts before cleanup."
            )
        if args.output == "json":
            print(state.encode(summary).decode(), end="", file=result_stream)
    sys.stdout = result_stream
    return status


if __name__ == "__main__":
    sys.exit(main())
