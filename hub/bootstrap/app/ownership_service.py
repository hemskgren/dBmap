import hashlib
from datetime import UTC, datetime
from itertools import pairwise

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import lock_device_writes
from app.models import DeviceOwnership, Group, Node, RegistrationRequest, User
from app.schemas import (
    DeviceOwnershipView,
    OwnershipAssignmentView,
    RegionalAssignmentImport,
    RegionalDeviceAssignments,
)


class OwnershipTargetNotFound(Exception):
    pass


class InactiveOwner(Exception):
    pass


class RegionalOwnershipConflict(Exception):
    pass


def _assignment_rows(db: Session, node_id: str) -> list[DeviceOwnership]:
    return list(db.scalars(
        select(DeviceOwnership)
        .where(DeviceOwnership.node_id == node_id)
        .order_by(DeviceOwnership.valid_from, DeviceOwnership.assignment_id)
    ))


def _owner_key(row: DeviceOwnership) -> tuple[str, str]:
    return row.owner_type, row.owner_user_id or row.owner_group_id


def get_ownership(db: Session, node_id: str) -> DeviceOwnershipView:
    normalized_id = node_id.upper()
    if db.get(Node, normalized_id) is None:
        raise OwnershipTargetNotFound

    assignments = []
    superseded = []
    for row in _assignment_rows(db, normalized_id):
        owner = db.get(
            User if row.owner_type == "user" else Group,
            row.owner_user_id or row.owner_group_id,
        )
        if owner is None:
            # The FK should prevent this; fail closed if a legacy database is inconsistent.
            raise OwnershipTargetNotFound
        history = superseded if row.superseded_by_regional_assignment_id else assignments
        history.append(
            OwnershipAssignmentView(
                assignment_id=row.assignment_id,
                regional_assignment_id=row.regional_assignment_id,
                owner_type=row.owner_type,
                owner_id=owner.user_id if row.owner_type == "user" else owner.group_id,
                owner_display_name=owner.display_name
                if row.owner_type == "user"
                else owner.name,
                valid_from=_utc(row.valid_from),
                valid_to=_utc(row.valid_to) if row.valid_to else None,
            )
        )
    current = next(
        (item for item in reversed(assignments) if item.valid_to is None), None
    )
    return DeviceOwnershipView(
        node_id=normalized_id,
        current_owner_type=current.owner_type if current else None,
        current_owner_id=current.owner_id if current else None,
        current_owner_display_name=current.owner_display_name if current else None,
        assignments=assignments,
        superseded_assignments=superseded,
    )


def get_owner_context(db: Session, node_id: str) -> dict | None:
    assignment = db.scalar(
        select(DeviceOwnership).where(
            DeviceOwnership.node_id == node_id.upper(),
            DeviceOwnership.valid_to.is_(None),
            DeviceOwnership.superseded_by_regional_assignment_id.is_(None),
        )
    )
    if assignment is None:
        return None
    owner_type = assignment.owner_type
    owner_id = (
        assignment.owner_user_id if owner_type == "user" else assignment.owner_group_id
    )
    owner = db.get(User if owner_type == "user" else Group, owner_id)
    if owner is None:
        return None
    return {
        "owner_type": owner_type,
        "owner_id": owner_id,
        "owner_status": owner.status,
        "owner_display_name": owner.display_name
        if owner_type == "user"
        else owner.name,
    }


def get_current_owner(db: Session, node_id: str) -> tuple[str, str, str] | None:
    owner = get_owner_context(db, node_id)
    if owner is None:
        return None
    return owner["owner_type"], owner["owner_id"], owner["owner_display_name"]


def set_owner(
    db: Session,
    node_id: str,
    owner_type: str | None,
    owner_id: str | None,
) -> DeviceOwnershipView:
    lock_device_writes(db)
    normalized_id = node_id.upper()
    node = db.get(Node, normalized_id)
    if node is None:
        raise OwnershipTargetNotFound

    if node.management_source == "regional":
        raise RegionalOwnershipConflict("Ownership is managed by Regional Hub.")

    current = db.scalar(
        select(DeviceOwnership).where(
            DeviceOwnership.node_id == normalized_id,
            DeviceOwnership.valid_to.is_(None),
            DeviceOwnership.superseded_by_regional_assignment_id.is_(None),
        )
    )
    if owner_type is not None and owner_id is not None:
        owner = db.get(User if owner_type == "user" else Group, owner_id)
        if owner is None:
            raise OwnershipTargetNotFound
        current_owner_id = (
            current.owner_user_id
            if current and current.owner_type == "user"
            else (current.owner_group_id if current else None)
        )
        if (
            current is not None
            and current.owner_type == owner_type
            and current_owner_id == owner_id
        ):
            return get_ownership(db, normalized_id)
        if owner.status != "active":
            raise InactiveOwner

    now = datetime.now(UTC)
    if current is not None:
        if current.regional_assignment_id:
            current.superseded_by_regional_assignment_id = current.regional_assignment_id
            db.add(DeviceOwnership(
                node_id=normalized_id, owner_type=current.owner_type,
                owner_user_id=current.owner_user_id, owner_group_id=current.owner_group_id,
                valid_from=current.valid_from, valid_to=now,
            ))
        else:
            current.valid_to = now
        db.flush()
    if owner_type is not None and owner_id is not None:
        db.add(
            DeviceOwnership(
                node_id=normalized_id,
                owner_type=owner_type,
                owner_user_id=owner_id if owner_type == "user" else None,
                owner_group_id=owner_id if owner_type == "group" else None,
                valid_from=now,
            )
        )
    db.commit()
    return get_ownership(db, normalized_id)


def add_initial_owner(
    db: Session,
    node_id: str,
    owner_type: str | None,
    owner_id: str | None,
) -> None:
    if owner_type is None and owner_id is None:
        return
    if owner_type is None or owner_id is None:
        raise ValueError("owner type and owner ID must be provided together")

    owner = db.get(User if owner_type == "user" else Group, owner_id)
    if owner is None:
        raise OwnershipTargetNotFound
    if owner.status != "active":
        raise InactiveOwner

    db.add(
        DeviceOwnership(
            node_id=node_id,
            owner_type=owner_type,
            owner_user_id=owner_id if owner_type == "user" else None,
            owner_group_id=owner_id if owner_type == "group" else None,
            valid_from=datetime.now(UTC),
        )
    )


def import_regional_assignments(db: Session, body: RegionalAssignmentImport) -> dict:
    planned = {(item.identity_type, str(item.identity_id)) for item in body.planned_identities}
    counts = {"changed": 0, "unchanged": 0, "conflicts": 0}
    results = []
    for item in body.items:
        try:
            if not body.dry_run:
                lock_device_writes(db)
            changed = _reconcile_assignments(db, body, item, planned)
            result = "changed" if changed else "unchanged"
            if not body.dry_run:
                db.commit()
            counts[result] += 1
            results.append({"local_device_id": item.local_device_id, "result": result})
        except (RegionalOwnershipConflict, IntegrityError) as exc:
            counts["conflicts"] += 1
            reason = str(exc) if isinstance(exc, RegionalOwnershipConflict) else "Concurrent ownership change; retry."
            results.append({"local_device_id": item.local_device_id, "result": "conflict", "reason": reason})
        finally:
            db.rollback()
    return {"dry_run": body.dry_run, **counts, "items": results}


def _reconcile_assignments(
    db: Session, body: RegionalAssignmentImport, item: RegionalDeviceAssignments,
    planned: set[tuple[str, str]],
) -> bool:
    node = db.get(Node, item.local_device_id)
    if node is None:
        raise RegionalOwnershipConflict("Local device is missing.")
    if node.management_source != "regional" or node.regional_hub_id != body.regional_hub_id:
        raise RegionalOwnershipConflict("Device is not managed by the configured Regional Hub.")
    regional_id = str(item.regional_device_id)
    if node.ownership_regional_device_id and (
        node.ownership_regional_device_id != regional_id
        or node.ownership_regional_hub_id != body.regional_hub_id
    ):
        raise RegionalOwnershipConflict("Regional device mapping changed.")
    bound = db.scalar(select(Node.node_id).where(
        Node.ownership_regional_hub_id == body.regional_hub_id,
        Node.ownership_regional_device_id == regional_id, Node.node_id != node.node_id,
    ))
    if bound is not None:
        raise RegionalOwnershipConflict("Regional device is mapped to another Local device.")
    digest = hashlib.sha256(item.model_dump_json().encode()).hexdigest()
    if node.ownership_revision is not None and (
        item.revision < node.ownership_revision
        or (item.revision == node.ownership_revision and digest != node.ownership_digest)
    ):
        raise RegionalOwnershipConflict("Regional assignment revision is stale or conflicts with its previous contents.")

    history = _assignment_rows(db, node.node_id)
    incoming = {str(row.assignment_id): row for row in item.assignments}
    imported = {row.regional_assignment_id: row for row in history if row.regional_assignment_id}
    if imported.keys() - incoming.keys():
        raise RegionalOwnershipConflict("Previously imported Regional history is missing.")
    for assignment_id, existing in imported.items():
        authoritative = incoming[assignment_id]
        if (
            _owner_key(existing) != (authoritative.owner_type, str(authoritative.owner_id))
            or _utc(existing.valid_from) != authoritative.valid_from
            or (existing.valid_to is not None and _utc(existing.valid_to) != authoritative.valid_to)
            or existing.superseded_by_regional_assignment_id
        ):
            raise RegionalOwnershipConflict("Existing Regional assignment history was changed.")

    owners = {(row.owner_type, str(row.owner_id)) for row in item.assignments}
    for owner_type, owner_id in sorted(owners):
        owner = db.get(User if owner_type == "user" else Group, owner_id)
        if owner is None:
            if (owner_type, owner_id) not in planned:
                raise RegionalOwnershipConflict(f"Missing {owner_type} identity {owner_id}.")
        elif owner.identity_source != "regional" or owner.regional_hub_id != body.regional_hub_id:
            raise RegionalOwnershipConflict(f"Conflicting {owner_type} identity {owner_id}.")

    original = [row for row in history if not row.regional_assignment_id and not row.superseded_by_regional_assignment_id]
    first = item.assignments[0] if item.assignments else None
    for previous, following in pairwise(original):
        if previous.valid_to is None or _utc(previous.valid_to) > _utc(following.valid_from):
            raise RegionalOwnershipConflict("Existing Local assignments overlap.")
    overlap = [row for row in original if row.valid_to is None or (first and _utc(row.valid_to) > first.valid_from)]
    duplicate_initial = None
    if overlap:
        # Only the original open row created during Local registration can be
        # archived automatically. Preserve the row and its timestamps for audit.
        if (
            node.ownership_revision is None and first is not None and len(overlap) == 1
            and overlap[0] is original[0] and overlap[0].valid_to is None
            and _owner_key(overlap[0]) == (first.owner_type, str(first.owner_id))
            and _utc(overlap[0].valid_from) <= _utc(node.created_at)
            and (first.valid_to is None or _utc(overlap[0].valid_from) < first.valid_to)
            and db.scalar(select(RegistrationRequest.node_id).where(RegistrationRequest.node_id == node.node_id))
        ):
            duplicate_initial = overlap[0]
        else:
            raise RegionalOwnershipConflict("Local history overlaps Regional ownership; review the original assignments.")

    changed = bool(duplicate_initial or incoming.keys() - imported.keys()) or any(
        imported[key].valid_to is None and incoming[key].valid_to is not None for key in imported
    )
    if body.dry_run:
        return changed

    if duplicate_initial is not None:
        duplicate_initial.superseded_by_regional_assignment_id = str(first.assignment_id)
    for assignment_id, existing in imported.items():
        if existing.valid_to is None and incoming[assignment_id].valid_to is not None:
            existing.valid_to = incoming[assignment_id].valid_to
    db.flush()  # Close old current rows before inserting the new current assignment.
    for assignment_id, row in incoming.items():
        if assignment_id in imported:
            continue
        db.add(DeviceOwnership(
            node_id=node.node_id, regional_assignment_id=assignment_id,
            owner_type=row.owner_type,
            owner_user_id=str(row.owner_id) if row.owner_type == "user" else None,
            owner_group_id=str(row.owner_id) if row.owner_type == "group" else None,
            valid_from=row.valid_from, valid_to=row.valid_to,
        ))
    if node.ownership_revision != item.revision:
        node.ownership_regional_hub_id = body.regional_hub_id
        node.ownership_regional_device_id = regional_id
        node.ownership_revision = item.revision
        node.ownership_digest = digest
    return changed


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
