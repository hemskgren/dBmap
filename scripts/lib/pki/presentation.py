"""Shared output modes for PKI operator commands."""

import argparse

TECHNICAL_FIELDS = {
    "permissions", "mode", "workspace_mode", "uid", "gid", "owner_uid", "owner_gid", "maj:min",
    "partuuid", "partition_uuid", "luks_uuid", "filesystem_uuid", "uuid",
    "sysfs", "udev", "raw_inventory", "mount_options",
}


def options(parser, *, inherited=False, verbose_alias=False):
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--brief", dest="output", action="store_const", const="brief",
                       default=argparse.SUPPRESS if inherited else "brief",
                       help="concise operator output (default)")
    detail_flags = ("--details", "--verbose") if verbose_alias else ("--details",)
    modes.add_argument(*detail_flags, dest="output", action="store_const", const="details",
                       default=argparse.SUPPRESS, help="include technical metadata")
    modes.add_argument("--json", dest="output", action="store_const", const="json",
                       default=argparse.SUPPRESS, help="emit machine-readable JSON")


def human_lines(value, depth=0, *, details=False):
    indent = "  " * depth
    if isinstance(value, dict):
        for key, entry in value.items():
            if not details and (entry in (None, "", [], {}) or key in TECHNICAL_FIELDS):
                continue
            label = human_value(key.replace("_", " "))
            label = label[0].upper() + label[1:] if label else label
            if isinstance(entry, (dict, list)) and entry:
                yield f"{indent}{label}"
                yield from human_lines(entry, depth + 1, details=details)
            else:
                yield f"{indent}{label}  {human_value(entry)}"
    elif isinstance(value, list):
        if not value:
            yield f"{indent}None"
        for index, entry in enumerate(value, start=1):
            if isinstance(entry, (dict, list)):
                yield f"{indent}[{index}]"
                yield from human_lines(entry, depth + 1, details=details)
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
