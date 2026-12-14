"""Resumable release of an already committed ICA state."""

import argparse
import json
import os
import shutil
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import ca, recovery, state, storage
from .profiles import now


def records_path(entry):
    records = state.private_workspace(Path(entry["records"]))
    if records.is_relative_to(Path(entry["mount"])):
        raise ValueError("Recovery records must be outside the CA partition")
    state.require_private_directory(records)
    return records


def pending_path(entry):
    return records_path(entry) / f"{entry['environment']}-{entry['ca']}.pending"


def private_destination(path, entry):
    path = state.private_workspace(path)
    if path.is_relative_to(Path(entry["mount"])) or path.is_relative_to(records_path(entry)):
        raise ValueError("Batch and transfer paths must be separate from CA storage and recovery records")
    state.require_private_directory(path.parent)
    return path


def file_hash(path):
    if not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode):
        raise ValueError(f"Expected a regular release file: {path}")
    return state.digest(path.read_bytes())


def signed_receipt(directory, entry):
    key = directory / "audit-public.pem"
    if file_hash(key) != entry["audit_key_sha256"]:
        raise ValueError("Receipt signer is not the approved CA audit key")
    manifest = directory / "receipt.json"
    state.run("openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", str(key),
              "-in", str(manifest), "-sigfile", str(directory / "receipt.sig"))
    receipt = state.read_json(manifest)
    if (receipt["version"], receipt["environment"], receipt["ca"], receipt["ca_fingerprint"]) != (
        1, entry["environment"], entry["ca"], entry["fingerprint"],
    ):
        raise ValueError("Receipt belongs to another CA or environment")
    return receipt


def latest_receipt(entry):
    by_sequence = {}
    for folder in records_path(entry).glob(f"{entry['environment']}-{entry['ca']}-*.receipt"):
        state.require_private_directory(folder)
        receipt = signed_receipt(folder, entry)
        sequence = receipt["sequence"]
        if sequence in by_sequence and by_sequence[sequence] != receipt:
            raise ValueError("Divergent recovery receipts at the same audit sequence")
        by_sequence[sequence] = receipt
    return by_sequence[max(by_sequence)] if by_sequence else None


def validate_lineage(snapshot, previous):
    if previous is None:
        return
    lines = (snapshot / "audit.jsonl").read_bytes().splitlines()
    sequence = previous["sequence"]
    if sequence < 1 or sequence > len(lines) or state.digest(
        state.encode(json.loads(lines[sequence - 1])),
    ) != previous["checkpoint"]:
        raise ValueError("CA audit history is stale or diverges from the latest retained receipt")
    for field in ("serial", "crlnumber"):
        if int((snapshot / field).read_text(), 16) < int(previous[field], 16):
            raise ValueError("CA serial or CRL counter is behind the retained receipt")

    if len(lines) == sequence and state.digest(state.backup_payload(snapshot)) != previous["snapshot_sha256"]:
        raise ValueError("CA snapshot diverges from the retained receipt at the same audit checkpoint")
    if len(lines) > sequence:
        inventory = {item["serial"]: item for item in ca.inventory(snapshot)}
        for serial, item in previous["issued"].items():
            current = inventory.get(serial, {})
            if (current.get("fingerprint_sha256") != item["fingerprint_sha256"]
                    or (item["revoked"] and current.get("revoked") != item["revoked"])):
                raise ValueError("Issued or revoked certificate history diverges from the retained receipt")
        if (previous["crl_sha256"] and (snapshot / "crlnumber").read_text().strip() == previous["crlnumber"]
                and file_hash(snapshot / "crl.pem") != previous["crl_sha256"]):
            raise ValueError("CRL differs from the retained receipt at the same counter")


def check_identity(snapshot, entry):
    settings = state.metadata(snapshot)
    if (settings["ca"], settings["role"], settings["environment"]) != (
        entry["ca"], entry["role"], entry["environment"],
    ):
        raise ValueError("Mounted CA identity does not match the storage registry")
    if "audit_key_sha256" in entry and file_hash(snapshot / "audit-public.pem") != entry["audit_key_sha256"]:
        raise ValueError("Mounted CA audit key differs from the storage registry")
    if "fingerprint" in entry and ca.issuer_details(snapshot).get("ca_fingerprint_sha256") != entry["fingerprint"]:
        raise ValueError("Mounted CA certificate differs from the storage registry")


def seal(snapshot, batch, entry, args, stage_public):
    previous = latest_receipt(entry)
    validate_lineage(snapshot, previous)
    result = recovery.validate_snapshot(snapshot)
    if previous and result["sequence"] == previous["sequence"]:
        raise ValueError("This state was already sealed; retry the existing batch instead")
    last_crl = last_revoke = 0
    for line in (snapshot / "audit.jsonl").read_bytes().splitlines():
        event = json.loads(line)
        if event["outcome"] == "success" and event["operation"] == "crl":
            last_crl = event["sequence"]
        if event["outcome"] == "success" and event["operation"] == "revoke":
            last_revoke = event["sequence"]
    if last_revoke > last_crl:
        raise ValueError("Generate a fresh CRL to cover the pending revocation before finalize")
    selection = sorted({serial.upper() for serial in args.serial})
    inventory = {item["serial"]: item for item in result["state"]["issued"]}
    if any(serial not in inventory or inventory[serial]["status"] != "issued" for serial in selection):
        raise ValueError("Only active issued certificates may be selected for release")
    crl = result["state"]["crl"]
    if crl and datetime.strptime(crl["next_update"], "%b %d %H:%M:%S %Y GMT").replace(tzinfo=UTC) <= now():
        raise ValueError("Generate a fresh CRL before releasing this state")
    for serial in selection:
        ca.verify(snapshot / "issued" / f"{serial}.pem", snapshot / "parent.pem",
                  snapshot / "ca.pem", server=True)
    if not selection and not (snapshot / "crl.pem").is_file():
        raise ValueError("Select an issued serial or generate a CRL before finalizing")
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=batch) as temp:
        stage = Path(temp)
        public = stage / "public"
        public.mkdir()
        for serial in selection or [None]:
            target = public / (serial or "crl-release")
            target.mkdir()
            stage_public(snapshot, argparse.Namespace(command="export", serial=serial, additional_anchor=[]), target)
        audit = public / "audit"
        audit.mkdir()
        stage_public(snapshot, argparse.Namespace(command="export-audit"), audit)
        payload = state.backup_payload(snapshot)
        passphrase = recovery.password(True)
        archive = stage / "ica-backup.gpg"
        state.write_new(archive, recovery.gpg(payload, passphrase))
        if recovery.gpg(archive.read_bytes(), passphrase, decrypt=True) != payload:
            raise ValueError("Read-back verification of encrypted backup failed")
        receipt = {
            "version": 1, "environment": entry["environment"], "ca": entry["ca"],
            "ca_fingerprint": result["ca_fingerprint_sha256"], "partition_uuid": entry["partition_uuid"],
            "sequence": result["sequence"], "checkpoint": result["checkpoint"],
            "serial": result["state"]["next_serial"], "crlnumber": result["state"]["next_crl"],
            "archive_sha256": file_hash(archive), "snapshot_sha256": state.digest(payload),
            "exports": {str(path.relative_to(public)): file_hash(path)
                        for path in sorted(public.rglob("*")) if path.is_file()},
            "issued": {serial: {"fingerprint_sha256": item["fingerprint_sha256"], "revoked": item["revoked"]}
                       for serial, item in inventory.items()},
            "crl_sha256": crl["sha256"] if crl else None,
            "selected_serials": selection, "operator": args.operator, "created_at": now().isoformat(),
        }
        shutil.copyfile(snapshot / "audit-public.pem", stage / "audit-public.pem")
        state.write_new(stage / "receipt.json", state.encode(receipt))
        state.run("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(snapshot / "audit-key.pem"),
                  "-in", str(stage / "receipt.json"), "-out", str(stage / "receipt.sig"))
        for path in stage.rglob("*"):
            state.sync(path)
        # Flush child directories after their files before committing the sealed stage.
        for path in sorted((path for path in stage.rglob("*") if path.is_dir()), reverse=True):
            state.sync(path)
        state.sync(stage)
        stage.rename(batch / "sealed")
        state.sync(batch)


def retain(sealed, entry, receipt):
    records = records_path(entry)
    name = f"{entry['environment']}-{entry['ca']}-{receipt['sequence']}-{receipt['checkpoint']}.receipt"
    destination = records / name
    if destination.exists():
        if signed_receipt(destination, entry) != receipt:
            raise ValueError("Recovery record conflicts with the sealed batch")
        return
    with tempfile.TemporaryDirectory(prefix=".record-", dir=records) as temp:
        stage = Path(temp)
        for name in ("receipt.json", "receipt.sig", "audit-public.pem"):
            state.write_new(stage / name, (sealed / name).read_bytes())
        state.sync(stage)
        stage.rename(destination)
        state.sync(records)


def verify_batch(batch, entry):
    sealed = batch / "sealed"
    receipt = signed_receipt(sealed, entry)
    if file_hash(sealed / "ica-backup.gpg") != receipt["archive_sha256"]:
        raise ValueError("Sealed encrypted backup digest mismatch")
    public = batch / "release" if (batch / "release").is_dir() else sealed / "public"
    files = {str(relative): file_hash(path) for relative, path in state.safe_files(public)}
    if files != receipt["exports"]:
        raise ValueError("Sealed public export digest mismatch")
    return receipt


def finish(args, entry, stage_public):
    if entry["role"] != "ica" or not {"fingerprint", "audit_key_sha256"} <= entry.keys():
        raise ValueError("Finalize requires an active ICA with pinned certificate and audit identities")
    batch = private_destination(args.batch, entry)
    marker = pending_path(entry)
    if marker.exists() and marker.read_text().strip() != str(batch):
        raise ValueError("Another batch is pending; resume that batch first")
    if not batch.exists():
        with storage.guarded(entry, args.workspace):
            batch.mkdir(mode=0o700)
            state.sync(batch.parent)
    state.require_private_directory(batch)
    if not (batch / "sealed").exists():
        with storage.guarded(entry, args.workspace), state.locked(args.workspace, True):
            if not marker.exists():
                with tempfile.TemporaryDirectory(prefix=".pending-", dir=marker.parent) as temp:
                    staged = Path(temp) / "pending"
                    state.write_new(staged, (str(batch) + "\n").encode())
                    os.link(staged, marker)
                    state.sync(marker.parent)
            snapshot = state.current(args.workspace)
            check_identity(snapshot, entry)
            try:
                seal(snapshot, batch, entry, args, stage_public)
            except (OSError, ValueError):
                if not (batch / "sealed").exists():
                    marker.unlink()
                    state.sync(marker.parent)
                raise
    receipt = verify_batch(batch, entry)
    if sorted({serial.upper() for serial in args.serial}) != receipt["selected_serials"]:
        raise ValueError("Retry with the same issued serial selection")
    if receipt["partition_uuid"] != entry["partition_uuid"]:
        raise ValueError("Batch came from a different storage partition")
    if not (batch / "release").exists():
        retain(batch / "sealed", entry, receipt)
        if any(path == Path(entry["mount"]) for _, _, _, path, _, _ in storage.mounts()):
            with storage.guarded(entry, args.workspace), state.locked(args.workspace, False):
                snapshot = state.current(args.workspace)
                check_identity(snapshot, entry)
                if state.audit_head(snapshot) != (receipt["sequence"], receipt["checkpoint"]):
                    raise ValueError("Mounted ICA has changed since the batch was sealed")
        storage.lock(entry)
        (batch / "sealed" / "public").rename(batch / "release")
        state.sync(batch / "sealed")
        state.sync(batch)
    if marker.exists():
        marker.unlink()
        state.sync(marker.parent)
    return report(batch, receipt)


def report(batch, receipt, *, upload=None):
    if upload is None:
        path = batch / "transfer.json"
        upload = state.read_json(path) if path.is_file() else {"status": "pending"}
    return {
        "batch": str(batch), "backup": "verified", "checkpoint": receipt["checkpoint"],
        "archive": str(batch / "sealed" / "ica-backup.gpg"), "export": "completed",
        "release": str(batch / "release"), "ica_lock": "verified before release",
        "external_transfer": upload,
    }


def transfer(args, entry):
    batch = private_destination(args.batch, entry)
    state.require_private_directory(batch)
    receipt = verify_batch(batch, entry)
    if not (batch / "release").is_dir():
        raise ValueError("Finalize and lock the ICA before transferring its backup")
    record_transfer(batch, {"status": "pending", "destination": str(args.destination)})
    outcome = {"status": "failed"}
    try:
        destination = private_destination(args.destination, entry)
        if destination.is_relative_to(batch):
            raise ValueError("Transfer destination must be outside the batch")
        with storage.transfer_mount(args.destination_mount, destination):
            if not destination.exists():
                with tempfile.TemporaryDirectory(prefix=".upload-", dir=destination.parent) as temp:
                    staged = Path(temp) / "backup"
                    state.write_new(staged, (batch / "sealed" / "ica-backup.gpg").read_bytes())
                    os.link(staged, destination)
                    state.sync(destination.parent)
            if file_hash(destination) != receipt["archive_sha256"]:
                raise ValueError("Destination object digest mismatch")
        outcome = {"status": "completed", "destination": str(destination)}
    except (OSError, ValueError) as error:
        outcome["reason"] = str(error)
    record_transfer(batch, outcome)
    return report(batch, receipt, upload=outcome)


def record_transfer(batch, outcome):
    with tempfile.TemporaryDirectory(prefix=".transfer-", dir=batch) as temp:
        stage = Path(temp) / "result"
        state.write_new(stage, state.encode(outcome))
        stage.replace(batch / "transfer.json")
        state.sync(batch)
