#!/usr/bin/env python3
"""Read-only PKI inspection and offline artifact verification."""

import argparse
import json
import os
import re
import shlex
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from lib.pki import ca, recovery, state


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the result as machine-readable JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("overview", "status", "layout", "issued", "revoked", "verify-state"):
        commands.add_parser(name, help={
            "overview": "discover CA state, artifacts and verification commands",
            "verify-state": "check internal consistency of one local CA workspace",
        }.get(name)).add_argument("workspace", type=Path)
    command = commands.add_parser("certificate")
    command.add_argument("certificate", type=Path)
    command.add_argument("--profile", choices=("root", "ica", "leaf"))
    command.add_argument("--san", action="append", default=[])
    commands.add_parser("csr").add_argument("request", type=Path)
    command = commands.add_parser("crl")
    command.add_argument("crl", type=Path)
    command.add_argument("--issuer", required=True, type=Path)
    command = commands.add_parser("verify", help="verify a PEM chain against independently trusted anchors")
    command.add_argument("certificate", type=Path, help="PEM certificate to verify, such as issued.pem")
    command.add_argument("--anchors", type=Path, nargs="?", help="PEM roots from trusted custody or verified against a separately recorded fingerprint")
    command.add_argument("--chain", type=Path, help="untrusted intermediate PEMs used to build the chain")
    command.add_argument("--crls", type=Path)
    command.add_argument("--at", type=int, help="verification time as Unix seconds")
    names = command.add_mutually_exclusive_group()
    names.add_argument("--dns")
    names.add_argument("--ip")
    command = commands.add_parser("verify-backup", help="check an encrypted backup against a retained checkpoint")
    command.add_argument("archive", type=Path)
    command.add_argument("--checkpoint", nargs="?", help="exact checkpoint recorded separately when this backup was created")
    command = commands.add_parser("verify-audit", help="verify a signed audit export against a pinned audit key")
    command.add_argument("directory", type=Path, help="output directory of export-audit")
    command.add_argument("--audit-key-sha256", nargs="?", help="SHA-256 of audit-public.pem from the independently trusted signer or ceremony record")
    for subcommand in commands.choices.values():
        subcommand.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                                help="emit the result as machine-readable JSON")
    return parser.parse_args(argv)



def layout(workspace, snapshot):
    artifacts = []
    for name, purpose, sensitivity in (
        ("ca.pem", "CA certificate", "public"),
        ("parent.pem", "Issuing root certificate", "public"),
        ("request.pem", "CA signing request", "public"),
        ("crl.pem", "Latest generated revocation list", "public"),
        ("issued", "Issued public certificates", "public"),
        ("audit-public.pem", "Audit verification key", "public"),
        ("key.pem", "CA signing key", "secret"),
        ("audit-key.pem", "Audit signing key", "secret"),
        ("state.json", "CA role, environment and cutoff settings", "restricted"),
        ("index", "Issuance and revocation database", "restricted"),
        ("serial", "Next certificate serial", "restricted"),
        ("crlnumber", "Next CRL number", "restricted"),
        ("audit.jsonl", "Offline operator audit journal", "restricted"),
    ):
        path = snapshot / name
        if path.exists():
            artifacts.append({"path": str(path), "mode": f"{path.stat().st_mode & 0o777:04o}",
                              "purpose": purpose, "classification": sensitivity})
    return {"workspace": str(workspace), "workspace_mode": f"{workspace.stat().st_mode & 0o777:04o}",
            "active_snapshot": str(snapshot), "active_pointer": str(workspace / "current"),
            "inactive_entries": sorted(str(path) for path in workspace.iterdir()
                                       if path.name != "current" and path != snapshot),
            "snapshot_notes": "Operations stage a full private copy and atomically replace current. "
                              "Inactive entries can contain private keys and are not rollback points.",
            "artifacts": artifacts, **state.metadata(snapshot)}


def command_line(*args):
    return shlex.join([sys.executable, str(Path(__file__).resolve()), *map(str, args)])


def require_digest(value, option, origin):
    if not value or not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError(f"{option} requires 64 hexadecimal characters. Use {origin}.")
    return value.lower()


def overview(workspace, snapshot):
    info = layout(workspace, snapshot)
    for name in ("ca.pem", "parent.pem"):
        path = snapshot / name
        if path.is_file():
            info["ca_certificate" if name == "ca.pem" else "parent_certificate"] = {
                "path": str(path), **ca.cert_info(path.read_bytes()),
            }

    sequence, checkpoint = state.audit_head(snapshot)
    key = snapshot / "audit-public.pem"
    info["audit"] = {
        "sequence": sequence, "current_checkpoint": checkpoint, "public_key": str(key),
        "public_key_file_sha256": state.digest(key.read_bytes()),
        "trusted_copy": "Record this hash from the trusted signing workspace during the ceremony.",
        "backup_checkpoints": [
            {"occurred_at": event["occurred_at"], "checkpoint": event["details"]["checkpoint"]}
            for event in map(json.loads, (snapshot / "audit.jsonl").read_bytes().splitlines())
            if event["operation"] == "backup" and event["outcome"] == "success"
            and "checkpoint" in event["details"]
        ],
    }
    rows = ca.inventory(snapshot)
    info["inventory"] = {
        "total": len(rows),
        "revoked": sum(row["status"] == "revoked" for row in rows),
        "issued_command": command_line("issued", workspace),
        "revoked_command": command_line("revoked", workspace),
    }
    crl = snapshot / "crl.pem"
    if crl.is_file():
        crl_details = ca.crl_info(crl, snapshot / "ca.pem")
        next_update = datetime.strptime(crl_details["next_update"], "%b %d %H:%M:%S %Y GMT").replace(tzinfo=UTC)
        last_update = datetime.strptime(crl_details["last_update"], "%b %d %H:%M:%S %Y GMT").replace(tzinfo=UTC)
        checked = ca.now()
        crl_status = ("expired" if checked >= next_update else
                      "not yet valid" if checked < last_update else "current by time")
        info["crl"] = {"path": str(crl), "status": crl_status, **crl_details}
    else:
        info["crl"] = {"status": "not generated"}

    root = snapshot / ("parent.pem" if (snapshot / "parent.pem").is_file() else "ca.pem")
    example = snapshot / "issued" / f"{rows[-1]['serial']}.pem" if rows else snapshot / "ca.pem"
    chain = ["--chain", snapshot / "ca.pem"] if rows and info["role"] == "ica" else []
    info["verification"] = {
        "internal_consistency": command_line("verify-state", workspace),
        "certificate_trust": (
            command_line("verify", example, "--anchors", "APPROVED_ROOT_PEM", *chain)
            if example.is_file() else None
        ),
        "root_candidate": command_line("certificate", root) if root.is_file() else None,
        "signed_audit_export": command_line(
            "verify-audit", "AUDIT_EXPORT_DIRECTORY", "--audit-key-sha256", "RECORDED_AUDIT_KEY_SHA256",
        ),
        "encrypted_backup": command_line(
            "verify-backup", "ENCRYPTED_BACKUP_FILE", "--checkpoint", "RECORDED_BACKUP_CHECKPOINT",
        ),
        "trust_requirements": [
            "Replace uppercase placeholders with approved inputs. Verify-state checks local consistency only.",
            "Compare a candidate root certificate fingerprint with the independently approved root record.",
            "Use the audit export directory and the independently recorded audit public-key file hash.",
            "Use the checkpoint for the selected backup from independent custody, not the current audit head.",
            "Audit exports and encrypted backups are outside CA snapshots; consult the export or backup record.",
        ],
    }
    for container in (workspace.parent, workspace.parent / "pki"):
        if (container / "lab.json").is_file():
            info["lab_artifacts_overview"] = command_line("overview", container)
            break
    return info


def lab_overview(workspace, lab):
    candidates = {"root": lab / "root", "issuer": lab / "issuer"}
    result = workspace / "result.json"
    if not result.is_file():
        result = lab.parent / "result.json"
    exports = {}
    if result.is_file():
        # Lab results are a locator, never a trust record. Only offer expected paths within the exercise.
        home = result.parent
        for name in ("replacement-issuer", "restored-issuer", "recovered-root", "recovery-issuer"):
            candidates[name] = home / name
        for name in ("original-public", "replacement-public", "recovered-root-public",
                     "audit-export", "replacement-backup.gpg", "root-backup.gpg"):
            if (home / name).exists():
                exports[name] = str(home / name)
    examples = {}
    for name in ("original-public", "replacement-public"):
        if name in exports:
            export = Path(exports[name])
            examples[name] = {
                "candidate_anchors": str(export / "anchors.pem"),
                "command": command_line("verify", export / "issued.pem", "--chain", export / "ca.pem",
                                        "--anchors", "APPROVED_ROOT_PEM", "--dns", "hub.lab"),
            }
    if "audit-export" in exports:
        examples["audit-export"] = {
            "trusted_signer_overview": command_line("overview", Path(exports["audit-export"]).parent / "replacement-issuer"),
            "command": command_line("verify-audit", exports["audit-export"],
                                    "--audit-key-sha256", "RECORDED_AUDIT_KEY_SHA256"),
        }
    for name in ("replacement-backup.gpg", "root-backup.gpg"):
        if name in exports:
            examples[name] = {
                "command": command_line("verify-backup", exports[name], "--checkpoint", "RECORDED_BACKUP_CHECKPOINT"),
            }
    return {
        "workspace": str(workspace), "ca_workspaces": {
            name: {"path": str(path), "overview": command_line("overview", path)}
            for name, path in candidates.items() if (path / "current").is_file()
        },
        "lab_artifacts": exports,
        "verification_examples": examples,
        "result": str(result) if result.is_file() else None,
        "note": "Select a CA overview to inspect identity and see verification commands. "
                "Lab artifact paths locate candidates; establish trust separately.",
    }


def execute(args, *, backup_passphrase=None):
    match args.command:
        case "certificate":
            certificate = ca.one_pem(args.certificate, "CERTIFICATE")
            if args.profile:
                ca.inspect_profile(certificate, args.profile, ca.sans(args.san) if args.san else ())
            return ca.cert_info(certificate)
        case "csr":
            return ca.csr_info(ca.one_pem(args.request, "CERTIFICATE REQUEST"), "PKI")
        case "crl":
            return ca.crl_info(args.crl, args.issuer)
        case "verify":
            if not args.certificate.is_file():
                raise ValueError(f"verify takes a PEM certificate file, not {args.certificate}. "
                                 "Use overview WORKSPACE to find certificate paths, or verify-state WORKSPACE "
                                 "to check a CA workspace.")
            if not args.anchors or not args.anchors.is_file():
                raise ValueError("--anchors must name a PEM root or bundle from trusted custody. "
                                 "Use overview WORKSPACE to locate candidates and compare each root fingerprint "
                                 "with the independently approved record before using it.")
            ca.verify(args.certificate, args.anchors, args.chain, args.at, args.dns, args.ip, args.crls)
            return {"verified": True}
        case "verify-audit":
            path = args.directory
            key = path / "audit-public.pem"
            if not all((path / name).is_file()
                       for name in ("audit-public.pem", "manifest.json", "manifest.sig", "audit.jsonl")):
                raise ValueError(f"{path} is not a signed audit export directory. "
                                 "Use the output directory from export-audit, not a CA workspace or current pointer. "
                                 "Use overview on the Lab directory to find its retained audit export.")
            expected = require_digest(
                args.audit_key_sha256, "--audit-key-sha256",
                "the audit public-key file hash from the trusted original signer overview or ceremony record",
            )
            if state.digest(key.read_bytes()) != expected:
                raise ValueError("Audit signer does not match the independently trusted key")
            state.run("openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", str(key),
                      "-in", str(path / "manifest.json"), "-sigfile", str(path / "manifest.sig"))
            manifest = state.read_json(path / "manifest.json")
            sequence, head = state.audit_head(path)
            if (manifest["sequence"] != sequence or manifest["checkpoint"] != head
                    or manifest["journal_sha256"] != state.digest((path / "audit.jsonl").read_bytes())):
                raise ValueError("Audit journal does not match the signed manifest")
            return manifest
        case "verify-backup":
            if not args.archive.is_file():
                raise ValueError("verify-backup takes the encrypted backup file created by backup. "
                                 "Use overview on the Lab directory to find its retained backup files.")
            expected = require_digest(
                args.checkpoint, "--checkpoint",
                "the checkpoint recorded independently for this backup, not the current workspace audit head",
            )
            with tempfile.TemporaryDirectory(prefix="dbmap-pki-verify-", dir="/dev/shm") as directory:
                snapshot = Path(directory)
                state.unpack(recovery.gpg(args.archive.read_bytes(), backup_passphrase or recovery.password(), decrypt=True), snapshot)
                result = recovery.validate_snapshot(snapshot)
                if result["checkpoint"] != expected:
                    raise ValueError("Backup checkpoint does not match the approved value")
                return result
    workspace = state.private_workspace(args.workspace)
    if args.command == "overview":
        for candidate in (workspace, workspace / "pki"):
            if (candidate / "lab.json").is_file():
                return lab_overview(workspace, candidate)
    if workspace.name == "current" and workspace.is_file():
        raise ValueError(f"current is a snapshot pointer. Inspect its CA workspace: {workspace.parent}")
    with state.locked(workspace, False):
        if not (workspace / "current").exists() and (workspace / "lab.json").is_file():
            raise ValueError(f"Select a CA workspace: {workspace / 'root'} or {workspace / 'issuer'}")
        snapshot = state.current(workspace)
        if args.command == "overview":
            return overview(workspace, snapshot)
        if args.command == "layout":
            return layout(workspace, snapshot)
        if args.command == "status":
            sequence, head = state.audit_head(snapshot)
            return {"workspace": str(workspace), **state.metadata(snapshot), **ca.issuer_details(snapshot),
                    "audit_sequence": sequence, "audit_checkpoint": head,
                    "renewal_window_days": 60 if state.metadata(snapshot)["mode"] == "production" else None}
        if args.command == "verify-state":
            return recovery.validate_snapshot(snapshot)
        rows = ca.inventory(snapshot)
        return [row for row in rows if args.command == "issued" or row["status"] == "revoked"]



def human_lines(value, depth=0):
    indent = "  " * depth
    if isinstance(value, dict):
        for key, entry in value.items():
            label = human_value(key.replace("_", " "))
            label = label[0].upper() + label[1:] if label else label
            if isinstance(entry, (dict, list)) and entry:
                yield f"{indent}{label}"
                yield from human_lines(entry, depth + 1)
            else:
                yield f"{indent}{label}  {human_value(entry)}"
    elif isinstance(value, list):
        if not value:
            yield f"{indent}None"
        for index, entry in enumerate(value, start=1):
            if isinstance(entry, (dict, list)):
                yield f"{indent}[{index}]"
                yield from human_lines(entry, depth + 1)
            else:
                yield f"{indent}- {human_value(entry)}"
    else:
        yield f"{indent}{human_value(value)}"


def human_value(value):
    if value is None:
        return "Unavailable"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, dict)) or value == "":
        return "None"
    # Certificate subjects and imported metadata can contain terminal control characters.
    return "".join(character if character.isprintable() else repr(character)[1:-1] for character in str(value))


def main():
    os.umask(0o077)
    try:
        args = parse()
        result = execute(args)
        if args.json:
            print(state.encode(result).decode(), end="")
        else:
            print("\n".join(human_lines(result)))
    except (ValueError, OSError, KeyError) as error:
        print(f"PKI verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
