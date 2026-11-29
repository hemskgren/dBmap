from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ExternalIdentity, GroupMembership, User
from app.pagination import (
    DEFAULT_PAGE_SIZE,
    ListOrder,
    PageResult,
    list_rows_page,
    search_filter,
)


class UserNotFound(Exception):
    pass


class IdentityConflict(Exception):
    pass


class LastActiveAdmin(Exception):
    pass


def list_users_page(
    db: Session,
    user_id: str | None = None,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: ListOrder = "newest",
    snapshot_id: int | None = None,
    search: str | None = None,
    status: str | None = None,
    role: str | None = None,
    exclude_group_id: str | None = None,
) -> PageResult[User]:
    filters = [User.user_id == user_id] if user_id is not None else []
    search_clause = search_filter(search, User.user_id, User.username, User.display_name)
    if search_clause is not None:
        filters.append(search_clause)
    if status is not None:
        filters.append(User.status == status)
    if role is not None:
        filters.append(User.role == role)
    if exclude_group_id is not None:
        filters.append(
            User.user_id.not_in(
                select(GroupMembership.user_id).where(
                    GroupMembership.group_id == exclude_group_id,
                    GroupMembership.valid_to.is_(None),
                )
            )
        )
    return list_rows_page(
        db, User, filters, (User.created_at, User.user_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )


def create_user(
    db: Session, display_name: str
) -> User:
    user = User(display_name=display_name.strip(), role="member")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def set_user_status(db: Session, user_id: str, status: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFound
    if user.role == "admin" and user.status == "active" and status == "disabled":
        active_admins = db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == "admin", User.status == "active")
        ) or 0
        if active_admins <= 1:
            raise LastActiveAdmin
    user.status = status
    db.commit()
    db.refresh(user)
    return user


def link_github_identity(db: Session, user_id: str, provider_subject: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFound
    existing = db.scalar(
        select(ExternalIdentity).where(
            ExternalIdentity.provider == "github",
            ExternalIdentity.provider_subject == provider_subject,
        )
    )
    if existing is not None:
        if existing.user_id == user_id and existing.status == "active":
            return user
        raise IdentityConflict

    db.add(
        ExternalIdentity(
            user_id=user_id,
            provider="github",
            provider_subject=provider_subject,
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise IdentityConflict from exc
    db.refresh(user)
    return user


def set_identity_status(
    db: Session, user_id: str, identity_id: str, status: str
) -> User:
    user = db.get(User, user_id)
    identity = db.get(ExternalIdentity, identity_id)
    if user is None or identity is None or identity.user_id != user_id:
        raise UserNotFound
    identity.status = status
    db.commit()
    db.refresh(user)
    return user
