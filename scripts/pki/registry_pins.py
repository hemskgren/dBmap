#!/usr/bin/env python3
"""Enroll missing Lab or active storage-registry identity pins after operator review."""

import argparse
import hashlib
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.pki import interactive, presentation, registry_pins, state


def parse():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", type=Path)
    parser.add_argument(
        "--expected-sha256",
        required=True,
        help="digest of the registry inspected before this operation",
    )
    parser.add_argument(
        "--fingerprint", required=True, help="witnessed CA certificate SHA-256"
    )
    parser.add_argument(
        "--audit-key-sha256",
        required=True,
        help="witnessed audit public-key file SHA-256",
    )
    parser.add_argument("--operator", required=True)
    parser.add_argument(
        "--qualification", action="store_true", help="require a dedicated Lab registry"
    )
    presentation.options(parser)
    return parser.parse_args()


def main():
    args = parse()
    pins = {"fingerprint": args.fingerprint, "audit_key_sha256": args.audit_key_sha256}
    try:
        entry, missing = registry_pins.inspect(
            args.registry, pins, qualification=args.qualification
        )
        if missing:
            if os.geteuid() != 0:
                raise ValueError(
                    "A custodian must run registry pin enrollment with sudo"
                )
            state.identifier(args.operator)
            if not sys.stdin.isatty():
                raise ValueError(
                    "Missing identity pins require explicit approval in an interactive terminal"
                )
            print("Witnessed CA certificate SHA-256  " + pins["fingerprint"])
            print("Witnessed audit-key SHA-256       " + pins["audit_key_sha256"])
            print("Compare both values with independent ceremony records.")
            print(
                "Only missing pins will be enrolled. Existing conflicting pins are rejected."
            )
            challenge_hash = hashlib.sha256(state.encode(pins)).hexdigest()[:16]
            challenge = f"ENROLL {entry['role']}/{entry['environment']}/{entry['ca']}/{challenge_hash}"
            interactive.confirm(
                challenge,
                f"Registry  {args.registry}\nOperator  {args.operator}\n"
                "Controlled operation  enroll missing identity pins",
            )
        result = registry_pins.enroll(
            args.registry,
            pins,
            expected_sha256=args.expected_sha256,
            operator=args.operator,
            qualification=args.qualification,
        )
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"FAIL  Registry pin enrollment: {error}", file=sys.stderr)
        return 1
    if args.output == "json":
        print(state.encode(result).decode(), end="")
    else:
        print(
            "PASS  Registry pins "
            + ("already match" if result["status"] == "already-matches" else "enrolled")
        )
        if args.output == "details":
            print("\n".join(presentation.human_lines(result, details=True)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
