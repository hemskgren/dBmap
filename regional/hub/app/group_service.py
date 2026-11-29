from datetime import UTC, datetime

from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Group, GroupMembership, User
from app.pagination import (
    DEFAULT_PAGE_SIZE,
    ListOrder,
    PageResult,
    compute_total_pages,
    count_rows,
    list_rows_page,
    page_offset,
    resolve_snapshot_id,
    search_filter,
    validate_page_params,
)


class GroupNotFound(Exception):
    pass


class InvalidGroupMember(Exception):
    pass


class GroupNameConflict(Exception):
    pass


class LastGroupOwner(Exception):
    pass


def list_groups_page(
    db: Session,
    user_id: str | None = None,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: ListOrder = "newest",
    snapshot_id: int | None = None,
    search: str | None = None,
    status: str | None = None,
    editable_only: bool = False,
) -> PageResult[Group]:
    filters = []
    if user_id is not None:
        memberships = select(GroupMembership.group_id).where(
            GroupMembership.user_id == user_id,
            GroupMembership.valid_to.is_(None),
        )
        if editable_only:
            memberships = memberships.where(GroupMembership.role.in_(("owner", "member")))
        filters.append(Group.group_id.in_(memberships))
    search_clause = search_filter(search, Group.group_id, Group.name)
    if search_clause is not None:
        filters.append(search_clause)
    if status is not None:
        filters.append(Group.status == status)
    return list_rows_page(
        db, Group, filters, (Group.created_at, Group.group_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )


def list_group_members_page(
    db: Session,
    group_id: str,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    snapshot_id: int | None = None,
    search: str | None = None,
    role: str | None = None,
) -> PageResult[tuple[GroupMembership, User]]:
    validate_page_params(page, page_size, "oldest")
    membership_rowid = literal_column("group_memberships.rowid")
    filters = [
        GroupMembership.group_id == group_id,
        GroupMembership.valid_to.is_(None),
    ]
    search_clause = search_filter(search, User.user_id, User.display_name)
    if search_clause is not None:
        filters.append(
            GroupMembership.user_id.in_(
                select(User.user_id).where(search_clause)
            )
        )
    if role is not None:
        filters.append(GroupMembership.role == role)

    current_max = db.scalar(
        select(func.max(membership_rowid))
        .select_from(GroupMembership)
        .where(*filters)
    )
    current_max = int(current_max) if current_max is not None else None
    effective_snapshot = resolve_snapshot_id(snapshot_id, current_max)
    page_filters = list(filters)
    if effective_snapshot is not None:
        page_filters.append(membership_rowid <= effective_snapshot)
    total = count_rows(db, GroupMembership, page_filters)
    statement = (
        select(GroupMembership, User)
        .join(User, User.user_id == GroupMembership.user_id)
        .where(*page_filters)
        .order_by(GroupMembership.role, User.display_name, User.user_id)
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    rows = [tuple(row) for row in db.execute(statement).all()]
    return PageResult(
        items=rows,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=compute_total_pages(total, page_size),
        order="oldest",
        snapshot_id=effective_snapshot,
    )


def is_current_member(db: Session, group_id: str, user_id: str) -> bool:
    return (
        _current_membership(db, group_id, user_id) is not None
    )


def create_group(
    db: Session,
    name: str,
    created_by_user_id: str,
    owner_user_id: str,
) -> Group:
    owner = db.get(User, owner_user_id)
    if owner is None or owner.status != "active":
        raise InvalidGroupMember
    if db.scalar(select(Group.group_id).where(Group.name == name)) is not None:
        raise GroupNameConflict
    group = Group(name=name, created_by_user_id=created_by_user_id)
    db.add(group)
    db.flush()
    db.add(
        GroupMembership(group_id=group.group_id, user_id=owner_user_id, role="owner")
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise GroupNameConflict from exc
    db.refresh(group)
    return group


def set_member_role(
    db: Session, group_id: str, user_id: str, role: str
) -> Group:
    group = db.get(Group, group_id)
    user = db.get(User, user_id)
    if group is None:
        raise GroupNotFound
    if user is None or user.status != "active":
        raise InvalidGroupMember
    current = _current_membership(db, group_id, user_id)
    if current is not None and current.role == role:
        return group
    if current is not None:
        _ensure_not_last_owner(db, group_id, current)
        current.valid_to = datetime.now(UTC)
        db.flush()
    db.add(GroupMembership(group_id=group_id, user_id=user_id, role=role))
    db.commit()
    db.refresh(group)
    return group


def remove_member(db: Session, group_id: str, user_id: str) -> Group:
    group = db.get(Group, group_id)
    if group is None:
        raise GroupNotFound
    current = _current_membership(db, group_id, user_id)
    if current is None:
        return group
    _ensure_not_last_owner(db, group_id, current)
    current.valid_to = datetime.now(UTC)
    db.commit()
    db.refresh(group)
    return group


def set_group_status(db: Session, group_id: str, status: str) -> Group:
    group = db.get(Group, group_id)
    if group is None:
        raise GroupNotFound
    group.status = status
    db.commit()
    db.refresh(group)
    return group


def _current_membership(
    db: Session, group_id: str, user_id: str
) -> GroupMembership | None:
    return db.scalar(
        select(GroupMembership).where(
            GroupMembership.group_id == group_id,
            GroupMembership.user_id == user_id,
            GroupMembership.valid_to.is_(None),
        )
    )


def _ensure_not_last_owner(
    db: Session, group_id: str, membership: GroupMembership
) -> None:
    if membership.role != "owner":
        return
    owner_count = (
        db.scalar(
            select(func.count())
            .select_from(GroupMembership)
            .where(
                GroupMembership.group_id == group_id,
                GroupMembership.role == "owner",
                GroupMembership.valid_to.is_(None),
            )
        )
        or 0
    )
    if owner_count <= 1:
        raise LastGroupOwner
