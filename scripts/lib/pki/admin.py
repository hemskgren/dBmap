"""Controlled offline CA operations shared by the administrative and Lab entry points."""

import argparse
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from . import ca, finalize, interactive, recovery, state, storage
from .profiles import UTC, now


def validate_target(snapshot, args):
    settings = state.metadata(snapshot)
    if (settings["environment"], settings["mode"]) != (args.environment, args.mode):
        raise ValueError("Selected environment or mode does not match stored CA identity")
    return settings



class OperationDeclined(ValueError):
    """The operator stopped before the controlled operation began."""


def confirm(args, ca_name):
    if args.mode == "production" or getattr(args, "qualify_storage", False) or args.command == "lab-destroy":
        challenge = f"{args.mode}/{args.environment}/{ca_name}/{args.command}"
        if not sys.stdin.isatty():
            raise OperationDeclined("Explicit operator confirmation requires an interactive terminal")
        try:
            interactive.confirm(
                challenge, f"CA workspace  {args.workspace}\nControlled operation  {args.command}",
            )
        except interactive.Cancelled as error:
            raise OperationDeclined("Explicit operator confirmation required") from error


def stage_public(stage, args, output):
    if args.command == "export-audit":
        journal = stage / "audit.jsonl"
        sequence, head = state.audit_head(stage)
        manifest = {"schema_version": 1, **state.metadata(stage), **ca.issuer_details(stage),
                    "sequence": sequence, "checkpoint": head,
                    "journal_sha256": state.digest(journal.read_bytes()),
                    "audit_key_sha256": state.digest((stage / "audit-public.pem").read_bytes())}
        shutil.copyfile(journal, output / "audit.jsonl")
        shutil.copyfile(stage / "audit-public.pem", output / "audit-public.pem")
        (output / "manifest.json").write_bytes(state.encode(manifest))
        state.run("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(stage / "audit-key.pem"),
                  "-in", str(output / "manifest.json"), "-out", str(output / "manifest.sig"))
        return
    for name in ("request.pem", "ca.pem", "parent.pem", "crl.pem"):
        if (stage / name).exists():
            shutil.copyfile(stage / name, output / name)
    if args.serial:
        serial = args.serial.upper()
        if not ca.SERIAL.fullmatch(serial):
            raise ValueError("Invalid certificate serial")
        issued = stage / "issued" / f"{serial}.pem"
        if not issued.is_file():
            raise ValueError("Certificate serial not found")
        shutil.copyfile(issued, output / "issued.pem")
        chain = issued.read_bytes()
        if state.metadata(stage)["role"] == "ica":
            chain += (stage / "ca.pem").read_bytes()
        (output / "chain.pem").write_bytes(chain)
    anchor = stage / ("parent.pem" if (stage / "parent.pem").exists() else "ca.pem")
    if anchor.exists():
        certificates = [anchor.read_bytes()]
        for path in args.additional_anchor:
            certificate = ca.one_pem(path, "CERTIFICATE")
            ca.inspect_profile(certificate, "root")
            state.run("openssl", "verify", "-x509_strict", "-check_ss_sig", "-trusted",
                      str(path), str(path))
            if certificate not in certificates:
                certificates.append(certificate)
        (output / "anchors.pem").write_bytes(b"".join(certificates))


def change(stage, args):
    match args.command:
        case "issue-ica":
            return ca.issue(stage, args, "ica")
        case "issue-leaf":
            return ca.issue(stage, args, "leaf")
        case "activate-issuer":
            return ca.activate(stage, args)
        case "revoke":
            return ca.revoke(stage, args)
        case "crl":
            return ca.generate_crl(stage, args.days)
        case "cutoff":
            settings = state.metadata(stage)
            if args.at.utcoffset() is None:
                raise ValueError("Cutoff requires an explicit timezone")
            cutoff = args.at.astimezone(UTC)
            field = "issuance_cutoff" if args.issuance_only else "service_cutoff"
            if not now() < cutoff < datetime.fromisoformat(settings[field]):
                raise ValueError("Cutoff must be in the future and earlier than the current cutoff")
            settings[field] = cutoff.isoformat()
            settings["issuance_cutoff"] = min(settings["issuance_cutoff"], cutoff.isoformat())
            (stage / "state.json").write_bytes(state.encode(settings))
            return {field: settings[field]}
    raise ValueError("Unknown offline operation")


def new_workspace(args, role):
    confirm(args, args.ca)
    args.workspace.mkdir(mode=0o700)
    try:
        with state.locked(args.workspace, True), state.transaction(args.workspace) as stage:
            details = ca.init_ca(stage, args, role)
            state.audit(stage, args, "success", details)
        return details
    except Exception:
        shutil.rmtree(args.workspace)
        raise


def lab_init(args):
    if args.mode != "lab":
        raise ValueError("Disposable Lab setup requires Lab mode")
    home = args.workspace
    home.mkdir(mode=0o700)
    try:
        with state.locked(home, True):
            root_args = argparse.Namespace(**{
                **vars(args), "workspace": home / "root", "command": "init-root",
                "ca": "dBmap-root-ca-1", "days": args.root_days,
            })
            issuer_args = argparse.Namespace(**{
                **vars(args), "workspace": home / "issuer", "command": "init-issuer",
                "ca": "dBmap-ica-1-1", "days": args.ica_days,
            })
            root_details = new_workspace(root_args, "root")
            new_workspace(issuer_args, "ica")
            root = state.current(root_args.workspace)
            issuer = state.current(issuer_args.workspace)
            root_args.command, root_args.csr = "issue-ica", issuer / "request.pem"
            root_args.name, root_args.days = issuer_args.ca, args.ica_days
            result = mutate(root_args)
            root = state.current(root_args.workspace)
            issuer_args.command = "activate-issuer"
            issuer_args.anchor = root / "ca.pem"
            issuer_args.certificate = root / "issued" / f"{result['serial']}.pem"
            issuer_args.anchor_fingerprint = root_details["ca_fingerprint_sha256"]
            mutate(issuer_args)
            (home / "lab.json").write_bytes(state.encode({"environment": args.environment, "mode": "lab"}))
            return {"root": str(home / "root"), "issuer": str(home / "issuer")}
    except Exception:
        shutil.rmtree(home)
        raise


def lab_destroy(args):
    if args.mode != "lab":
        raise ValueError("Only a disposable Lab environment can be destroyed")
    with state.locked(args.workspace, True):
        if (args.workspace / "lab.json").is_symlink() or state.read_json(
            args.workspace / "lab.json",
        ) != {"environment": args.environment, "mode": "lab"}:
            raise ValueError("Workspace is not the selected disposable Lab")
        if {path.name for path in args.workspace.iterdir()} != {"root", "issuer", "lab.json"}:
            raise ValueError("Unexpected files in Lab workspace")
        root, issuer = args.workspace / "root", args.workspace / "issuer"
        with state.locked(root, True), state.locked(issuer, True):
            validate_target(state.current(root), args)
            validate_target(state.current(issuer), args)
            confirm(args, "disposable-lab")
            shutil.rmtree(args.workspace)
    return {"destroyed": str(args.workspace)}


def restore(args, passphrase=None, entry=None):
    confirm(args, args.checkpoint)
    args.workspace.mkdir(mode=0o700)
    try:
        with state.locked(args.workspace, True), state.transaction(args.workspace) as stage:
            encrypted = args.archive.read_bytes()
            payload = recovery.gpg(encrypted, passphrase or recovery.password(), decrypt=True)
            state.unpack(payload, stage)
            validate_target(stage, args)
            result = recovery.validate_snapshot(stage)
            if result["checkpoint"] != args.checkpoint:
                raise ValueError("Backup does not match the approved external audit checkpoint")
            if entry:
                finalize.check_identity(stage, entry)
                if entry["role"] == "ica":
                    if (state.digest(encrypted) != args.recovery_receipt["archive_sha256"]
                            or state.digest(payload) != args.recovery_receipt["snapshot_sha256"]):
                        raise ValueError("Archive differs from the latest retained recovery receipt")
                    finalize.validate_lineage(stage, args.recovery_receipt)
            state.audit(stage, args, "success", {**ca.issuer_details(stage),
                                                   "backup_checkpoint": result["checkpoint"],
                                                   "backup_sequence": result["sequence"],
                                                   "retired_signer": getattr(args, "retired_signer", None)})
        return result
    except Exception:
        shutil.rmtree(args.workspace)
        raise


def mutate(args, passphrase=None):
    with state.locked(args.workspace, True):
        source = state.current(args.workspace)
        settings = validate_target(source, args)
        try:
            confirm(args, settings["ca"])
            if args.command in {"export", "export-audit", "backup"}:
                return publish_output(source, args, passphrase)
            with state.transaction(args.workspace, source) as stage:
                details = change(stage, args)
                state.audit(stage, args, "success", {**ca.issuer_details(stage), **details})
            return details
        except (ValueError, OSError):
            with state.transaction(args.workspace, state.current(args.workspace)) as stage:
                state.audit(stage, args, "denied", ca.issuer_details(stage))
            raise


def publish_output(source, args, passphrase):
    path = (args.archive if args.command == "backup" else args.output).absolute()
    if path.resolve() != path or path.is_relative_to(args.workspace) or path.exists():
        raise ValueError("Export requires a new canonical destination outside the CA workspace")
    with tempfile.TemporaryDirectory(prefix=".pki-export-", dir=path.parent) as temp:
        output = Path(temp)
        artifact = output / "artifact"
        with state.transaction(args.workspace, source) as stage:
            details = ca.issuer_details(stage)
            if args.command == "backup":
                recovery.validate_snapshot(stage)
            state.audit(stage, args, "prepared", details)
            if args.command == "backup":
                state.write_new(artifact, recovery.gpg(state.backup_payload(stage), passphrase or recovery.password(True)))
            else:
                artifact.mkdir()
                stage_public(stage, args, artifact)
            details["sequence"], details["checkpoint"] = state.audit_head(stage)
        if args.command == "backup":
            os.link(artifact, path)
        else:
            path.mkdir()
            for item in artifact.iterdir():
                os.link(item, path / item.name)
        state.sync(path.parent)
        with state.transaction(args.workspace, state.current(args.workspace)) as stage:
            state.audit(stage, args, "success", details)
        return details


def execute(args, *, lab_passphrase=None):
    if lab_passphrase is not None and args.mode != "lab":
        raise ValueError("In-process passphrase reuse is Lab-only")
    args.workspace = state.private_workspace(args.workspace)
    state.identifier(args.environment)
    state.identifier(args.operator)
    if (args.mode == "lab") != args.environment.startswith("lab-"):
        raise ValueError("Lab environments must use a lab- identifier reserved for Lab mode")
    qualification = getattr(args, "qualify_storage", False)
    if qualification and args.mode != "lab":
        raise ValueError("Storage qualification uses only disposable Lab identities")
    if args.mode == "production" or qualification:
        if args.command in {"lab-init", "lab-destroy"}:
            raise ValueError("This operation requires Lab mode without a storage registry")
        return production(args)
    if getattr(args, "storage", None):
        raise ValueError("Lab storage requires explicit --qualify-storage")
    match args.command:
        case "finalize" | "transfer-backup" | "cleanup-lab-storage":
            raise ValueError("Use a registered production ICA for this command")
        case "init-root":
            return new_workspace(args, "root")
        case "init-issuer":
            return new_workspace(args, "ica")
        case "lab-init":
            return lab_init(args)
        case "lab-destroy":
            return lab_destroy(args)
        case "restore":
            return restore(args, lab_passphrase)
        case _:
            return mutate(args, lab_passphrase)




def production(args):
    entry = storage.registry(getattr(args, "storage", None),
                             qualification=getattr(args, "qualify_storage", False))
    if args.environment != entry["environment"] or args.workspace != Path(entry["mount"]) / entry["ca"]:
        raise ValueError("Selected environment or workspace does not match the storage registry")
    records = finalize.records_path(entry)
    with state.locked(records, True):
        if args.command == "finalize":
            return finalize.finish(args, entry, stage_public)
        if args.command == "transfer-backup":
            return finalize.transfer(args, entry)
        if finalize.pending_path(entry).exists():
            raise ValueError("Finalize the pending ICA batch before changing CA state")
        with storage.guarded(entry, args.workspace):
            if args.command in {"init-root", "init-issuer"}:
                role = "root" if args.command == "init-root" else "ica"
                if args.ca != entry["ca"] or role != entry["role"]:
                    raise ValueError("CA initialization target does not match the storage registry")
                if getattr(args, "qualify_storage", False):
                    contents = set(Path(entry["mount"]).iterdir())
                    if contents - {Path(entry["mount"]) / "lost+found"}:
                        raise ValueError("Initialize qualification only on an empty dedicated Lab filesystem")
                return new_workspace(args, role)
            if args.command == "cleanup-lab-storage":
                if not getattr(args, "qualify_storage", False):
                    raise ValueError("Only dedicated qualification state may be removed")
                with state.locked(args.workspace, True):
                    snapshot = state.current(args.workspace)
                    validate_target(snapshot, args)
                    finalize.check_identity(snapshot, entry)
                    confirm(args, entry["ca"])
                    shutil.rmtree(args.workspace)
                    state.sync(Path(entry["mount"]))
                return {"removed_lab_workspace": str(args.workspace)}
            if args.command == "restore":
                retired = getattr(args, "retired_signer", None)
                if not retired or not re.fullmatch(r"[a-fA-F0-9-]{8,64}", retired) or retired == entry["partition_uuid"]:
                    raise ValueError("Identify and attest retirement of the previous signing partition")
                if not {"fingerprint", "audit_key_sha256"} <= entry.keys():
                    raise ValueError("A promoted workspace requires approved CA and audit key pins")
                if (Path("/dev/disk/by-partuuid") / retired).exists():
                    raise ValueError("Disconnect the retired signing device before promotion")
                if entry["role"] == "ica":
                    args.recovery_receipt = finalize.latest_receipt(entry)
                    if (not args.recovery_receipt or args.checkpoint != args.recovery_receipt["checkpoint"]
                            or retired != args.recovery_receipt["partition_uuid"]):
                        raise ValueError("Restore requires the latest approved ICA receipt and retired signer")
                return restore(args, entry=entry)
            with state.locked(args.workspace, False):
                snapshot = state.current(args.workspace)
                finalize.check_identity(snapshot, entry)
                active_ica = entry["role"] == "ica" and (snapshot / "ca.pem").is_file()
                if active_ica:
                    if not {"fingerprint", "audit_key_sha256"} <= entry.keys():
                        raise ValueError("Pin the activated ICA certificate and audit key before routine use")
                    finalize.validate_lineage(snapshot, finalize.latest_receipt(entry))
            if active_ica and args.command in {"export", "export-audit"}:
                raise ValueError("Use finalize to release active ICA artifacts after verified backup and lock")
            return mutate(args)
