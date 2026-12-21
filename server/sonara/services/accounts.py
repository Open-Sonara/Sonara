"""User and role management."""

from __future__ import annotations

import re
import secrets
import unicodedata
import uuid
from collections.abc import Sequence

from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.security import hash_password
from sonara.core.timeutil import utcnow
from sonara.models import Role, User, UserPreferences, UserRole
from sonara.services import audit, connections
from sonara.services.permissions import ADMIN_ROLE

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
PASSWORD_MIN, PASSWORD_MAX = 10, 256


def normalize_username(username: str) -> str:
    return username.strip().lower()


def validate_username(username: str) -> str:
    value = normalize_username(username)
    if not USERNAME_RE.fullmatch(value):
        raise ValidationFailed(
            {
                "username": [
                    "must be 3-32 characters: letters, digits, '_', '.', '-' and start with a letter or digit"
                ]
            }
        )
    return value


def password_problems(password: str, username: str | None = None) -> list[str]:
    problems = []
    if len(password) < PASSWORD_MIN:
        problems.append(f"must be at least {PASSWORD_MIN} characters")
    if len(password) > PASSWORD_MAX:
        problems.append(f"must be at most {PASSWORD_MAX} characters")
    if username and password.strip().lower() == username.strip().lower():
        problems.append("must not be the same as the username")
    return problems


def validate_password(password: str, username: str | None = None, field: str = "password") -> None:
    problems = password_problems(password, username)
    if problems:
        raise ValidationFailed({field: problems})


def normalize_email(email: str | None) -> str | None:
    if email is None:
        return None
    email = email.strip()
    return email.lower() or None


def get_roles(db: Session, codes: Sequence[str]) -> list[Role]:
    unique = sorted(set(codes))
    roles = list(db.scalars(select(Role).where(Role.code.in_(unique))))
    found = {r.code for r in roles}
    missing = [c for c in unique if c not in found]
    if missing:
        raise ValidationFailed({"roles": [f"unknown role(s): {', '.join(missing)}"]})
    if not roles:
        raise ValidationFailed({"roles": ["at least one role is required"]})
    return roles


def list_roles(db: Session) -> list[Role]:
    return list(db.scalars(select(Role).order_by(Role.code)))


def get_user(db: Session, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("User not found.")
    return user


def find_by_login(db: Session, login: str) -> User | None:
    value = login.strip().lower()
    if not value:
        return None
    return db.scalar(
        select(User).where(or_(func.lower(User.username) == value, func.lower(User.email) == value))
    )


def admin_exists(db: Session) -> bool:
    stmt = select(
        exists().where(UserRole.user_id == User.id, UserRole.role_id == Role.id, Role.code == ADMIN_ROLE)
    )
    return bool(db.scalar(stmt))


def _active_admin_count(db: Session, excluding: uuid.UUID | None = None) -> int:
    stmt = (
        select(func.count(func.distinct(User.id)))
        .join(UserRole, UserRole.user_id == User.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(Role.code == ADMIN_ROLE, User.is_active.is_(True))
    )
    if excluding is not None:
        stmt = stmt.where(User.id != excluding)
    return int(db.scalar(stmt) or 0)


def create_user(
    db: Session,
    *,
    username: str,
    password: str,
    display_name: str | None,
    email: str | None,
    role_codes: Sequence[str],
    actor: User | None = None,
    ip_address: str | None = None,
    email_verified: bool = False,
) -> User:
    username = validate_username(username)
    validate_password(password, username)
    email = normalize_email(email)
    roles = get_roles(db, role_codes)
    user = User(
        username=username,
        display_name=(display_name or "").strip() or username,
        email=email,
        email_verified=email_verified and email is not None,
        password_hash=hash_password(password),
        password_changed_at=utcnow(),
        roles=roles,
        preferences=UserPreferences(),
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:  # the request's transaction is rolled back by the caller
        raise _uniqueness_conflict(exc) from exc
    audit.record(
        db,
        "user.create",
        actor=actor or user,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        details={"username": username, "roles": [r.code for r in roles]},
    )
    from sonara.services import hooks

    hooks.emit(db, "user.created", {"user_id": str(user.id), "username": user.username})
    return user


def free_username(db: Session, hint: str | None) -> str:
    """A username nobody has, derived from ``hint`` (a name another app used): lower-case letters, digits, ``_``,
    ``.`` and ``-``, a number appended when taken, ``migrated-…`` when nothing usable is left."""
    folded = (
        unicodedata.normalize("NFKD", (hint or "").strip().lower()).encode("ascii", "ignore").decode("ascii")
    )
    base = re.sub(r"[^a-z0-9_.-]+", ".", folded).strip("._-")[:24].strip("._-")
    if not USERNAME_RE.fullmatch(base):
        base = ""
    candidates = [base, *(f"{base}-{n}" for n in range(2, 51))] if base else []
    for candidate in candidates:
        taken = db.scalar(select(User.id).where(func.lower(User.username) == candidate).limit(1))
        if taken is None:
            return candidate
    while True:
        candidate = f"migrated-{secrets.token_hex(4)}"
        if db.scalar(select(User.id).where(func.lower(User.username) == candidate).limit(1)) is None:
            return candidate


def create_inactive_user(db: Session, *, username_hint: str | None, display_name: str | None,
                         role_codes: Sequence[str], actor: User) -> User:  # fmt: skip
    """An account that can't sign in yet (Sonara Migration, Phase 38): disabled, with no usable password
    (``password_set`` false) and no e-mail address, holding data imported for a person until they claim it through a
    claim invitation (``invites.user_id``; :func:`claim_user`). Nothing is copied from the other app but a name:
    never a password, a token or an address that would count as verified."""
    username = free_username(db, username_hint)
    roles = get_roles(db, role_codes)
    name = " ".join((display_name or "").split())[:64] or username
    user = User(username=username, display_name=name, email=None, email_verified=False,
                password_hash=hash_password(secrets.token_urlsafe(32)), password_set=False, is_active=False,
                roles=roles, preferences=UserPreferences())  # fmt: skip
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:  # the request's transaction is rolled back by the caller
        raise _uniqueness_conflict(exc) from exc
    audit.record(db, "user.create", actor=actor, target_type="user", target_id=user.id,
                 details={"username": username, "roles": [r.code for r in roles], "inactive": True,
                          "origin": "migration"})  # fmt: skip
    return user


def claim_user(db: Session, user: User, *, username: str, password: str, display_name: str | None,
               email: str | None, email_verified: bool) -> User:  # fmt: skip
    """A person takes over an inactive account made for them (a claim invitation, Phase 38): they choose its
    username (kept when unchanged), password, display name and address; the account becomes active. Refused for an
    account that is already in use."""
    if user.kind != "person" or user.is_active or user.password_set:
        raise Forbidden("This invitation is invalid, expired or already used.")
    username = validate_username(username)
    validate_password(password, username)
    if username != user.username.lower():
        taken = db.scalar(select(User.id).where(func.lower(User.username) == username, User.id != user.id))
        if taken is not None:
            raise Conflict(
                "That username is already taken.", details={"fields": {"username": ["already taken"]}}
            )
        user.username = username
    name = (display_name or "").strip()
    if name:
        if len(name) > 64:
            raise ValidationFailed({"display_name": ["must be 1-64 characters"]})
        user.display_name = name
    address = normalize_email(email)
    if address is not None:
        user.email = address
    user.email_verified = bool(email_verified and user.email is not None)
    user.password_hash = hash_password(password)
    user.password_changed_at = utcnow()
    user.password_set = True
    user.is_active = True
    try:
        db.flush()
    except IntegrityError as exc:  # the request's transaction is rolled back by the caller
        raise _uniqueness_conflict(exc) from exc
    return user


def _uniqueness_conflict(exc: IntegrityError) -> Conflict:
    text = str(exc.orig)
    if "email" in text:
        return Conflict(
            "That email address is already in use.", details={"fields": {"email": ["already in use"]}}
        )
    return Conflict("That username is already taken.", details={"fields": {"username": ["already taken"]}})


def update_user(
    db: Session,
    user: User,
    *,
    actor: User,
    display_name: str | None = None,
    email: str | None = None,
    email_set: bool = False,
    is_active: bool | None = None,
    role_codes: Sequence[str] | None = None,
    password: str | None = None,
    ip_address: str | None = None,
) -> tuple[User, bool]:
    """Apply admin edits. Returns ``(user, revoke_sessions)``."""
    changes: dict[str, object] = {}
    revoke = False

    if display_name is not None:
        name = display_name.strip()
        if not name or len(name) > 64:
            raise ValidationFailed({"display_name": ["must be 1-64 characters"]})
        user.display_name = name
        changes["display_name"] = name
    if email_set:
        user.email = normalize_email(email)
        user.email_verified = user.email is not None  # set by an administrator
        changes["email"] = user.email
    if role_codes is not None:
        roles = get_roles(db, role_codes)
        removing_admin = ADMIN_ROLE in user.role_codes and ADMIN_ROLE not in {r.code for r in roles}
        if removing_admin:
            if user.id == actor.id:
                raise Forbidden("You cannot remove your own administrator role.")
            if _active_admin_count(db, excluding=user.id) == 0:
                raise Conflict("At least one active administrator must remain.")
        user.roles = roles
        changes["roles"] = [r.code for r in roles]
    if is_active is not None and is_active != user.is_active:
        if not is_active:
            if user.id == actor.id:
                raise Forbidden("You cannot disable your own account.")
            if ADMIN_ROLE in user.role_codes and _active_admin_count(db, excluding=user.id) == 0:
                raise Conflict("At least one active administrator must remain.")
            revoke = True
        user.is_active = is_active
        changes["is_active"] = is_active
        db.flush()
        from sonara.services.blend import members as blend_members

        blend_members.on_account_switched(db, user)  # Phase 42: the playlists of their Blends follow
    if password is not None:
        validate_password(password, user.username)
        user.password_hash = hash_password(password)
        user.password_changed_at = utcnow()
        changes["password"] = "changed"  # noqa: S105 - audit marker, never the password
        revoke = True

    if not changes:
        raise BadRequest("No changes supplied.")
    if role_codes is not None or is_active is not None:
        connections.recheck(db, user.id)
    try:
        db.flush()
    except IntegrityError as exc:  # the request's transaction is rolled back by the caller
        raise _uniqueness_conflict(exc) from exc
    audit.record(
        db,
        "user.update",
        actor=actor,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        details=changes,
    )
    return user, revoke


def delete_user(db: Session, user: User, *, actor: User, ip_address: str | None = None) -> None:
    if user.id == actor.id:
        raise Forbidden("You cannot delete your own account.")
    if ADMIN_ROLE in user.role_codes and _active_admin_count(db, excluding=user.id) == 0:
        raise Conflict("At least one active administrator must remain.")
    from sonara.services.vault import protection

    operation = protection.guard(
        db,
        "user.delete",
        actor_id=actor.id,
        origin=protection.current_origin(),
        entities=[("user", str(user.id))],
        summary=f"Deleting the account “{user.username}”",
    )
    audit.record(
        db,
        "user.delete",
        actor=actor,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        details={"username": user.username},
    )
    from sonara.services.migrate import cleanup as migrate_cleanup

    # server sources they connected pass to another administrator (everyone's imported data from them stays); their
    # own uploads and exports go, files included (Phase 38)
    migrate_cleanup.on_user_deleted(db, user, actor)
    # Phase 41: their Time Machine images (files; the rows go with the account)
    from sonara.services.timemachine import images as timemachine_images

    timemachine_images.on_user_deleted(db, user.id)
    # Phase 44: the pictures in their Visualizer presets (files), and their name on the lights somebody opened to them
    from sonara.services.visualizer import accounts as visualizer_accounts

    visualizer_accounts.on_user_deleted(db, user.id)
    # Phase 42: their Blends pass to someone else (or go when nobody can run them) and their memberships end
    from sonara.services.blend import members as blend_members

    blend_members.on_user_deleted(db, user)
    # Phase 40: a deletion record (so restoring an older backup doesn't bring the account back) and the person's own
    # recycle bin entries go with them
    from sonara.services.vault import deletions

    deletions.user_deleted(db, user, actor_id=actor.id)
    from sonara.services.storage import metering

    metering.forget(db, [user.id])  # Phase 43: the server's traffic totals stay, without the person
    from sonara.services.insights import privacy as insights_privacy

    insights_privacy.account_deleted(
        db, user.id
    )  # their files from Insights and the schedules of their reports
    db.delete(user)
    db.flush()
    protection.finish(db, operation.id, status="completed")


def list_users(
    db: Session, *, q: str | None, limit: int, cursor: str | None
) -> tuple[list[User], str | None]:
    stmt = select(User).where(User.kind == "person").order_by(func.lower(User.username), User.id)
    if q:
        pattern = f"%{q.strip().lower().replace('%', r'\%').replace('_', r'\_')}%"
        stmt = stmt.where(
            or_(
                func.lower(User.username).like(pattern),
                func.lower(User.display_name).like(pattern),
                func.lower(User.email).like(pattern),
            )
        )
    if cursor:
        last_name, last_id = decode_cursor(cursor, 2)
        try:
            last_uuid = uuid.UUID(str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        stmt = stmt.where(
            or_(
                func.lower(User.username) > str(last_name),
                (func.lower(User.username) == str(last_name)) & (User.id > last_uuid),
            )
        )
    rows = list(db.scalars(stmt.limit(limit + 1)))
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = encode_cursor([last.username.lower(), str(last.id)])
    return rows[:limit], next_cursor
