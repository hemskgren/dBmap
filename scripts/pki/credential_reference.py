#!/usr/bin/env python3
"""Update a non-secret credential locator in an existing Lab storage registry."""

import argparse
import os
import stat
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.pki import presentation, state, storage


def update(path, reference):
    if os.geteuid() != 0:
        raise ValueError("A custodian must run registry updates with sudo")
    path = path.absolute()
    entry = storage.registry(path, qualification=True)
    if reference is None:
        entry.pop("credential_ref", None)
    else:
        entry["credential_ref"] = storage.credential_reference(reference)
    state.replace_json(path, entry, mode=stat.S_IMODE(path.stat().st_mode))
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", type=Path)
    value = parser.add_mutually_exclusive_group(required=True)
    value.add_argument("--reference", help="non-secret vault: or custody: locator only")
    value.add_argument("--clear", action="store_true")
    presentation.options(parser)
    args = parser.parse_args()
    try:
        entry = update(args.registry, args.reference)
    except (ValueError, OSError, KeyError) as error:
        print(f"FAIL  Registry update: {error}", file=sys.stderr)
        return 1
    if args.output == "json":
        print(state.encode({"status": "PASS", "registry": entry}).decode(), end="")
    else:
        print(storage.credential_guidance(entry["role"], entry["environment"], entry.get("credential_ref")))
        print("PASS  Registry metadata updated")
        if args.output == "details":
            print("\n".join(presentation.human_lines(entry, 1, details=True)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
