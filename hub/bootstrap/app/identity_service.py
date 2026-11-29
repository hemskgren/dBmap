from sqlalchemy import MetaData, Table, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ExternalIdentity, Group, User
from app.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    SQLITE_ROWID,
    ListOrder,
    PageResult,
    compute_total_pages,
    count_rows,
    max_sqlite_rowid,
    page_offset,
    resolve_snapshot_id,
    validate_page_params,
)
from app.schemas import UserIdentityView, UserView


class UserNotFound(Exception):
    pass


class IdentityConflict(Exception):
    pass


def _user_view(user: User) -> UserView:
    identities = sorted(
        user.external_identities, key=lambda item: (item.provider, item.identity_id)
    )
    return UserView(
        user_id=user.user_id,
        identity_source=user.identity_source,
        regional_hub_id=user.regional_hub_id,
        display_name=user.display_name,
        status=user.status,
        created_at=user.created_at,
        updated_at=user.updated_at,
        external_identities=[
            UserIdentityView(
                identity_id=identity.identity_id,
                provider=identity.provider,
                provider_subject=identity.provider_subject,
                status=identity.status,
                created_at=identity.created_at,
                last_authenticated_at=identity.last_authenticated_at,
            )
            for identity in identities
        ],
    )


def list_users_page(
    db: Session,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: ListOrder = "newest",
    snapshot_id: int | None = None,
) -> PageResult[UserView]:
    """
    Return one page of users.

    Ordering is ``created_at`` with ``user_id`` as tie-breaker. Snapshot freezes
    on SQLite ``rowid`` because ``user_id`` is a UUID and is not monotonic.
    """
    order = validate_page_params(page, page_size, order)
    current_max = max_sqlite_rowid(db, User)
    effective_snapshot = resolve_snapshot_id(snapshot_id, current_max)
    filters = []
    if effective_snapshot is not None:
        filters.append(SQLITE_ROWID <= effective_snapshot)

    total = count_rows(db, User, filters)
    statement = select(User)
    for clause in filters:
        statement = statement.where(clause)
    if order == "newest":
        statement = statement.order_by(User.created_at.desc(), User.user_id.desc())
    else:
        statement = statement.order_by(User.created_at.asc(), User.user_id.asc())
    rows = db.scalars(
        statement.offset(page_offset(page, page_size)).limit(page_size)
    ).all()
    return PageResult(
        items=[_user_view(user) for user in rows],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=compute_total_pages(total, page_size),
        order=order,
        snapshot_id=effective_snapshot,
    )


def list_users(db: Session) -> list[UserView]:
    """Backward-compatible helper: first page capped at the maximum page size."""
    return list_users_page(db, page=1, page_size=MAX_PAGE_SIZE).items


def get_user(db: Session, user_id: str) -> UserView:
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFound
    return _user_view(user)


def create_user(db: Session, display_name: str) -> UserView:
    user = User(display_name=display_name.strip())
    db.add(user)
    db.commit()
    return _user_view(user)


def set_user_status(db: Session, user_id: str, status: str) -> UserView:
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFound
    user.status = status
    db.commit()
    return _user_view(user)


def link_github_identity(db: Session, user_id: str, provider_subject: str) -> UserView:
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
            return _user_view(user)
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
    return _user_view(user)


def set_identity_status(
    db: Session, user_id: str, identity_id: str, status: str
) -> UserView:
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFound
    identity = db.get(ExternalIdentity, identity_id)
    if identity is None or identity.user_id != user_id:
        raise UserNotFound
    identity.status = status
    db.commit()
    return _user_view(user)

def clean_regional_owners(
    db: Session, hub_id: str, inventory: set[tuple[str, str]], *, dry_run: bool,
) -> dict:
    """Select unreferenced identities under the caller's transaction."""
    connection = db.connection()
    inspector = inspect(connection)
    tables = MetaData()
    dependencies = {"users": [], "groups": []}
    for name in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(name):
            target = fk["referred_table"]
            if target in dependencies:
                table = Table(name, tables, autoload_with=connection, resolve_fks=False)
                dependencies[target].extend(
                    (table, table.c[column]) for column in fk["constrained_columns"]
                )
    retained, removals = [], []
    for kind, model, pk, name in (
        ("user", User, User.user_id, User.display_name),
        ("group", Group, Group.group_id, Group.name),
    ):
        records = db.execute(
            select(model, pk, name).where(
                model.identity_source == "regional", model.regional_hub_id == hub_id,
            ).order_by(pk)
        )
        for record, identity_id, display_name in records:
            entry = {"identity_type": kind, "identity_id": identity_id, "display_name": display_name}
            reasons = []
            if (kind, identity_id) in inventory:
                reasons.append("Required by Regional device ownership")
            for table, column in dependencies[model.__tablename__]:
                matches = select(1).select_from(table).where(column == identity_id)
                if table.name == "device_ownership":
                    for predicate, reason in (
                        (
                            table.c.valid_to.is_(None) & table.c.superseded_by_regional_assignment_id.is_(None),
                            "Current Local device ownership",
                        ),
                        (
                            table.c.valid_to.is_not(None) | table.c.superseded_by_regional_assignment_id.is_not(None),
                            "Local device assignment history",
                        ),
                    ):
                        if db.scalar(matches.where(predicate).limit(1)):
                            reasons.append(reason)
                elif db.scalar(matches.limit(1)):
                    reasons.append(f"Local references in {table.name}")
            if reasons:
                retained.append({**entry, "reasons": reasons})
            else:
                removals.append(entry)
                if not dry_run:
                    db.delete(record)
    if not dry_run:
        db.commit()
    return {"dry_run": dry_run, "removals": removals, "retained": retained}
