import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Group, GroupMembership, LoginSession, User

_REJECTED_BOOTSTRAP_PASSWORDS = frozenset({
    "replace-with-a-long-unique-admin-password",
    "replace-with-a-long-unique-member-password",
    "replace-with-another-long-unique-password",
})


def _password_hash(password: str, salt: bytes | None = None) -> str:
    if not 14 <= len(password) <= 1024:
        raise ValueError("bootstrap passwords must be between 14 and 1024 characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32
    )
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if (
            algorithm != "scrypt"
            or (n, r, p) != ("16384", "8", "1")
            or len(salt_hex) != 32
            or len(digest_hex) != 64
        ):
            return False
        salt = bytes.fromhex(salt_hex)
        digest = hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=2**14,
            r=8,
            p=1,
            dklen=32,
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def bootstrap_accounts(db: Session, principal_ids: dict[str, str] | None = None) -> None:
    configured = [
        (
            settings.bootstrap_admin_username,
            settings.bootstrap_admin_password,
            settings.bootstrap_admin_display_name,
            "admin",
        ),
        (
            settings.bootstrap_member_1_username,
            settings.bootstrap_member_1_password,
            settings.bootstrap_member_1_display_name,
            "member",
        ),
        (
            settings.bootstrap_member_2_username,
            settings.bootstrap_member_2_password,
            settings.bootstrap_member_2_display_name,
            "member",
        ),
    ]
    if any(not username or not password for username, password, _, _ in configured):
        raise RuntimeError("configure all three Regional bootstrap usernames and passwords")
    if any(password in _REJECTED_BOOTSTRAP_PASSWORDS for _, password, _, _ in configured):
        raise RuntimeError("Replace the documented Regional bootstrap example passwords with unique secrets.")
    if any(not 14 <= len(password) <= 1024 for _, password, _, _ in configured):
        raise RuntimeError("Regional bootstrap passwords must be between 14 and 1024 characters.")
    if len({username.casefold() for username, *_ in configured}) != len(configured):
        raise RuntimeError("Regional bootstrap usernames must be distinct")

    users: list[User] = []
    for username, password, display_name, role in configured:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            pinned = (principal_ids or {}).get(username)
            if pinned is not None and db.get(User, pinned) is not None:
                pinned = None
            user = User(
                username=username,
                display_name=display_name,
                password_hash=_password_hash(password),
                role=role,
                **({"user_id": pinned} if pinned else {}),
            )
            db.add(user)
            db.flush()
        users.append(user)

    group = db.scalar(select(Group).where(Group.name == "Community Members"))
    if group is None:
        group = Group(name="Community Members", created_by_user_id=users[0].user_id)
        db.add(group)
        db.flush()
    for user in users[1:]:
        membership = db.scalar(
            select(GroupMembership).where(
                GroupMembership.group_id == group.group_id,
                GroupMembership.user_id == user.user_id,
                GroupMembership.valid_to.is_(None),
            )
        )
        if membership is None:
            db.add(
                GroupMembership(
                    group_id=group.group_id, user_id=user.user_id, role="member"
                )
            )
    db.commit()


def authenticate_password(db: Session, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == username))
    if user is None or user.status != "active" or not user.login_enabled:
        _verify_password(password, _password_hash("invalid-password-placeholder"))
        return None
    if not _verify_password(password, user.password_hash):
        return None
    return user


def create_session(db: Session, user: User) -> str:
    if not user.login_enabled:
        raise ValueError("user has no configured login credentials")
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    db.add(
        LoginSession(
            token_hash=token_hash,
            user_id=user.user_id,
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.session_ttl_s),
        )
    )
    db.commit()
    return token


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def resolve_session(db: Session, token: str) -> User | None:
    session = db.get(LoginSession, token_digest(token))
    if session is None:
        return None
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= datetime.now(UTC):
        return None
    user = db.get(User, session.user_id)
    if user is None or user.status != "active" or not user.login_enabled:
        return None
    return user


def revoke_session(db: Session, token: str) -> None:
    session = db.get(LoginSession, token_digest(token))
    if session is not None:
        db.delete(session)
        db.commit()


def issue_hub_credential() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode()).hexdigest()


def enrollment_identity(hub_id: str, generation: int) -> tuple[str, int, str]:
    """Stable Regional identity for one issued Local Hub credential generation."""
    if generation < 1:
        raise ValueError("enrollment generation must be positive")
    return f"regional.inbound.{hub_id}", generation, f"{hub_id}-{generation}"
