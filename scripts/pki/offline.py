#!/usr/bin/env python3
"""Sensitive PKI operations for an explicitly selected offline workspace."""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

# Direct execution sets sys.path to scripts/pki rather than scripts.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.pki import admin, presentation, state


def options(parser):
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--mode", choices=("lab", "production"), required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--storage", type=Path, help="root-owned storage registry")
    parser.add_argument("--qualify-storage", action="store_true", help="use production guards with disposable Lab profiles")
    presentation.options(parser)


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init-root", "init-issuer"):
        command = commands.add_parser(name)
        command.add_argument("--ca", required=True)
        if name == "init-root":
            command.add_argument("--days", type=int)
    command = commands.add_parser("activate-issuer")
    command.add_argument("--certificate", type=Path, required=True)
    command.add_argument("--anchor", type=Path, required=True)
    command.add_argument("--anchor-fingerprint", required=True)
    for name in ("issue-ica", "issue-leaf"):
        command = commands.add_parser(name)
        command.add_argument("--csr", type=Path, required=True)
        command.add_argument("--days", type=int)
        if name == "issue-ica":
            command.add_argument("--name", required=True)
        else:
            command.add_argument("--san", action="append", required=True)
    command = commands.add_parser("cutoff")
    command.add_argument("--at", type=datetime.fromisoformat, required=True)
    command.add_argument("--issuance-only", action="store_true")
    command = commands.add_parser("revoke")
    command.add_argument("serial")
    command.add_argument("--reason", choices=("keyCompromise", "CACompromise", "superseded",
                                              "cessationOfOperation"), required=True)
    command = commands.add_parser("crl")
    command.add_argument("--days", type=int, default=7)
    command = commands.add_parser("export")
    command.add_argument("output", type=Path)
    command.add_argument("--serial")
    command.add_argument("--additional-anchor", type=Path, action="append", default=[])
    commands.add_parser("export-audit").add_argument("output", type=Path)
    for name in ("backup", "restore"):
        command = commands.add_parser(name)
        command.add_argument("archive", type=Path)
        if name == "restore":
            command.add_argument("--checkpoint", required=True)
            command.add_argument("--retired-signer", help="previous signing partition UUID, confirmed retired")
    command = commands.add_parser("lab-init")
    command.add_argument("--root-days", type=int)
    command.add_argument("--ica-days", type=int)
    commands.add_parser("lab-destroy")
    commands.add_parser("cleanup-lab-storage")
    command = commands.add_parser("finalize")
    command.add_argument("--batch", required=True, type=Path)
    command.add_argument("--serial", action="append", default=[])
    command = commands.add_parser("transfer-backup")
    command.add_argument("--batch", required=True, type=Path)
    command.add_argument("--destination", required=True, type=Path)
    command.add_argument("--destination-mount", required=True, type=Path)
    for subcommand in commands.choices.values():
        presentation.options(subcommand, inherited=True)
    return parser.parse_args(argv)


def main():
    os.umask(0o077)
    args = parse()
    try:
        result = admin.execute(args)
        if args.output == "json":
            print(state.encode(result).decode(), end="")
        else:
            status = "FAIL" if result.get("external_transfer", {}).get("status") == "failed" else "PASS"
            print(f"{status}  {args.command}")
            print("\n".join(presentation.human_lines(result, 1, details=args.output == "details")))
        if args.command == "transfer-backup" and result["external_transfer"]["status"] != "completed":
            return 1
    except (ValueError, OSError, KeyError) as error:
        print(f"FAIL  PKI operation rejected: {error}", file=sys.stderr)
        if args.command == "finalize":
            print("Finalize incomplete. Keep the batch path and retry finalize after resolving the error.",
                  file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
