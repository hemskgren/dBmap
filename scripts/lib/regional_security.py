"""Create the Regional security file from the generic template and enabled Local Hub IDs.

The file names environment variables. It does not contain secret values.
An existing file is compared and never replaced.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

if __package__:
    from . import installation
else:
    import installation

_HUB_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_CREDENTIAL_ID_LIMIT = 64
_EPOCH_LIMIT = 64
_TEMPLATE = Path("deploy/regional/sp-security.json")
_OUTPUT = Path("deployments/regional/sp-security.json")
_CREDENTIAL_FIELDS = (
    "id",
    "principal_id",
    "generation",
    "epoch",
    "secret_env",
    "purpose",
    "method",
    "direction",
    "optional",
)


def outbound_credential(hub_id: str) -> dict[str, object]:
    """One optional Regional outbound credential for a Local Hub ID."""
    prefix = hub_id.upper().replace("-", "_")
    return {
        "id": f"regional.outbound.{hub_id}",
        "principal_id": hub_id,
        "generation": 1,
        "epoch": f"{hub_id}-api-1",
        "secret_env": f"{prefix}_API_TOKEN",
        "purpose": "peer API client",
        "method": "bearer",
        "direction": "outbound",
        "optional": True,
    }


def _accept_hub_id(hub_id: str) -> None:
    credential = outbound_credential(hub_id)
    secret_env = str(credential["secret_env"])
    if (
        _HUB_ID.fullmatch(hub_id) is None
        or len(str(credential["id"])) > _CREDENTIAL_ID_LIMIT
        or len(str(credential["epoch"])) > _EPOCH_LIMIT
        or _ENV_NAME.fullmatch(secret_env) is None
    ):
        raise installation.InstallationError(
            f"Hub ID {hub_id!r} cannot be used as an outbound credential."
        )


def _load_template(root: Path) -> dict:
    path = root / _TEMPLATE
    if not path.is_file():
        raise installation.InstallationError(f"Generic security configuration is missing: {path}")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise installation.InstallationError(
            f"Generic security configuration is invalid: {path}"
        ) from exc
    credentials = body.get("credentials") if isinstance(body, dict) else None
    if not isinstance(credentials, list) or not all(isinstance(row, dict) for row in credentials):
        raise installation.InstallationError(f"Generic security configuration is invalid: {path}")
    return body


def _enabled_local_hubs(root: Path) -> list[str]:
    entries = installation.load_catalog(root)
    hub_ids: list[str] = []
    for entry in entries.values():
        if entry.role != "local" or not entry.enabled:
            continue
        if not entry.env_file.is_file():
            raise installation.InstallationError(f"Environment file is missing: {entry.env_file}")
        values = installation.parse_env_file(entry.env_file)
        hub_id = values.get(entry.hub_id_variable, "").strip()
        if not hub_id:
            raise installation.InstallationError(
                f"{entry.hub_id_variable} in {entry.env_file} must be set."
            )
        _accept_hub_id(hub_id)
        if hub_id in hub_ids:
            raise installation.InstallationError(
                f"Hub ID {hub_id} is used by more than one enabled Local installation."
            )
        hub_ids.append(hub_id)
    return hub_ids


def proposed_configuration(root: Path) -> dict:
    """Generic Regional security file plus one outbound row per enabled Local Hub."""
    template = _load_template(root)
    proposed = copy.deepcopy(template)
    rows = [outbound_credential(hub_id) for hub_id in _enabled_local_hubs(root)]
    credentials = [*proposed["credentials"], *rows]
    for key in ("id", "secret_env", "epoch"):
        values = [row[key] for row in credentials if key in row]
        if len(values) != len(set(values)):
            raise installation.InstallationError(
                f"Generated security configuration has duplicate {key} values."
            )
    proposed["credentials"] = credentials
    return proposed


def _credential_rows(body: dict) -> list[dict] | None:
    rows = body.get("credentials")
    if not isinstance(rows, list):
        return None
    if not all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in rows):
        return None
    return rows


def structural_diff(existing: dict, proposed: dict) -> list[str]:
    """Identifier differences only. Formatting and key order are ignored."""
    lines: list[str] = []
    for key in ("schema_version", "domain"):
        if existing.get(key) != proposed.get(key):
            lines.append(f"{key}: existing {existing.get(key)!r}, generated {proposed.get(key)!r}")
    if existing.get("participants") != proposed.get("participants"):
        lines.append("participants differ")
    if existing.get("bootstrap_principals") != proposed.get("bootstrap_principals"):
        lines.append("bootstrap principals differ")
    for key in sorted(set(existing) - set(proposed) - {"credentials"}):
        lines.append(f"unexpected {key}")
    existing_rows = _credential_rows(existing)
    proposed_rows = _credential_rows(proposed)
    if existing_rows is None or proposed_rows is None:
        lines.append("credentials differ")
        return lines
    existing_by_id = {row["id"]: row for row in existing_rows}
    proposed_by_id = {row["id"]: row for row in proposed_rows}
    for row in proposed_rows:
        cred_id = row["id"]
        current = existing_by_id.get(cred_id)
        if current is None:
            lines.append(f"added {cred_id}")
            continue
        fields = list(_CREDENTIAL_FIELDS)
        for field in sorted(set(current) | set(row)):
            if field not in fields:
                fields.append(field)
        for field in fields:
            if current.get(field) == row.get(field):
                continue
            if field not in _CREDENTIAL_FIELDS:
                lines.append(f"{cred_id} {field} differs")
                continue
            lines.append(
                f"{cred_id} {field}: existing {current.get(field)!r}, generated {row.get(field)!r}"
            )
    for row in existing_rows:
        if row["id"] not in proposed_by_id:
            lines.append(f"removed {row['id']}")
    return lines


def _read_existing(path: Path) -> dict:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise installation.InstallationError(
            "Regional security configuration exists but is not valid JSON. "
            "The existing file was not changed."
        ) from exc
    if not isinstance(body, dict):
        raise installation.InstallationError(
            "Regional security configuration exists but is not a JSON object. "
            "The existing file was not changed."
        )
    return body


def _report_existing(path: Path, proposed: dict) -> None:
    existing = _read_existing(path)
    if existing == proposed:
        print("Regional security configuration matches the generated configuration.")
        return
    print(
        "Regional security configuration differs from the generated configuration. "
        "The existing file was not changed."
    )
    for line in structural_diff(existing, proposed):
        print(line)


def ensure_regional_security(root: Path) -> None:
    """Create the Regional security file, or report how an existing file differs."""
    proposed = proposed_configuration(root)
    path = root / _OUTPUT
    if path.exists():
        _report_existing(path, proposed)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(proposed, indent=2) + "\n").encode()
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        _report_existing(path, proposed)
        return
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(payload)
    print(f"Created {path.relative_to(root)}")
