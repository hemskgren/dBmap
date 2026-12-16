#!/usr/bin/env python3
"""Read-only Linux PKI qualification readiness checks; never unlocks or writes media."""

import argparse
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.pki import presentation, readiness, state, storage


def parse():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device",
        type=Path,
        required=True,
        help="whole USB disk under /dev/disk/by-id/usb-*",
    )
    parser.add_argument("--root-storage", type=Path)
    parser.add_argument("--ica-storage", type=Path)
    parser.add_argument("--operator", default=os.environ.get("USER", ""))
    presentation.options(parser)
    return parser.parse_args()


def checks(args):
    results = readiness.host_checks()
    try:
        inventory = storage.usb_inventory(args.device)
        disk = inventory["device"]
        storage.check_idle_usb(disk)
        results.append(
            readiness.check(
                "Selected USB device",
                True,
                f"{disk['model'] or 'USB'} serial {disk['serial']} is idle",
                "Select the exact attached whole USB disk by its /dev/disk/by-id/usb-* path.",
            )
        )
    except (OSError, ValueError, KeyError) as error:
        results.append(
            readiness.check(
                "Selected USB device",
                False,
                str(error),
                "Resolve the device identity or close its mounts and mappings, then rerun preflight.",
            )
        )
        return results

    entries = {}
    for role, path in (("root", args.root_storage), ("ica", args.ica_storage)):
        if path is None:
            continue
        try:
            entry = storage.registry(path, qualification=True)
            if entry["role"] != role:
                raise ValueError(f"{path} is not a {role.upper()} registry")
            alias = Path("/dev/disk/by-id") / entry["device_id"]
            partition = Path("/dev/disk/by-partuuid") / entry["partition_uuid"]
            if storage.device_number(alias) != storage.device_number(partition):
                raise ValueError(
                    f"{role.upper()} registry does not identify its registered physical partition"
                )
            entries[role] = entry
            storage.require_locked(entry)
        except (OSError, ValueError, KeyError) as error:
            results.append(
                readiness.check(
                    f"{role.upper()} registry and lock state",
                    False,
                    str(error),
                    "Use the approved root-owned Lab registry and ensure its registered volume is unmounted and locked.",
                )
            )
    if entries:
        results.extend(
            readiness.registry_checks(entries, disk, operator_uid=os.geteuid())
        )
    results.append(
        readiness.check(
            "Independent trust references",
            False,
            "Not examined by preflight; verify certificate and audit-key identities against independent ceremony records",
            "Do not enroll or replace pins until the independent references have been checked.",
            status="NOT TESTED",
        )
    )
    return results


def main():
    args = parse()
    results = checks(args)
    passed = readiness.passed(results)
    if args.output == "json":
        print(
            state.encode(
                {"result": "PASS" if passed else "FAIL", "checks": results}
            ).decode(),
            end="",
        )
    elif args.output == "details":
        for item in results:
            print(f"{item['status']}  {item['name']}: {item['detail']}")
            if item["remediation"]:
                print(f"  Next: {item['remediation']}")
    else:
        failures = [item for item in results if item["status"] == "FAIL"]
        untested = sum(item["status"] == "NOT TESTED" for item in results)
        print(
            f"{'PASS' if passed else 'FAIL'}  Linux PKI readiness: "
            f"{len(results) - len(failures)} checks passed or not tested; {len(failures)} blockers; "
            f"{untested} not tested"
        )
        for item in failures:
            print(f"FAIL  {item['name']}: {item['detail']}")
            print(f"  Next: {item['remediation']}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
