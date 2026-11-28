"""First-run setup state machine."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Forbidden, SetupAdminExists, SetupAlreadyCompleted
from sonara.core.security import constant_time_equals
from sonara.core.timeutil import utcnow
from sonara.models import LibraryRoot, User
from sonara.services import accounts, audit
from sonara.services.permissions import ADMIN_ROLE
from sonara.services.settings import SetupState, get_group, put_group

# Arbitrary constant used as a PostgreSQL advisory lock key for first-admin creation.
_SETUP_LOCK_KEY = 0x50_4E_41_52  # "SONR"-ish


@dataclass(slots=True)
class SetupStatus:
    completed: bool
    admin_exists: bool
    requires_setup_token: bool
    steps: dict[str, bool]


def get_state(db: Session) -> SetupState:
    return get_group(db, "setup", SetupState)


def is_completed(db: Session) -> bool:
    return get_state(db).completed


def status(db: Session) -> SetupStatus:
    state = get_state(db)
    has_admin = accounts.admin_exists(db)
    has_root = bool(db.scalar(select(exists().where(LibraryRoot.id.isnot(None)))))
    return SetupStatus(
        completed=state.completed,
        admin_exists=has_admin,
        requires_setup_token=get_settings().setup_token is not None and not has_admin,
        steps={
            "admin": has_admin,
            "library": has_root,
            "audio": state.audio_saved,
            "integrations": state.integrations_reviewed,
            "background": state.background_saved,
        },
    )


def create_first_admin(
    db: Session,
    *,
    username: str,
    password: str,
    display_name: str | None,
    email: str | None,
    setup_token: str | None,
    ip_address: str | None,
) -> User:
    # Serialize concurrent attempts: only the first request can create the administrator.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SETUP_LOCK_KEY})
    if is_completed(db) or accounts.admin_exists(db):
        raise SetupAdminExists("An administrator has already been created. Sign in to continue setup.")
    configured_token = get_settings().setup_token
    if configured_token is not None and not constant_time_equals(
        setup_token or "", configured_token.get_secret_value()
    ):
        raise Forbidden("The setup token is incorrect. Find it in your SONARA_SETUP_TOKEN configuration.")
    user = accounts.create_user(
        db,
        username=username,
        password=password,
        display_name=display_name,
        email=email,
        role_codes=[ADMIN_ROLE],
        ip_address=ip_address,
        email_verified=True,
    )
    user.last_login_at = utcnow()
    audit.record(
        db, "setup.admin_created", actor=user, target_type="user", target_id=user.id, ip_address=ip_address
    )
    return user


def mark_step(db: Session, step: str) -> None:
    state = get_state(db)
    if state.completed:
        return
    field = {
        "audio": "audio_saved",
        "integrations": "integrations_reviewed",
        "background": "background_saved",
    }[step]
    if not getattr(state, field):
        put_group(db, "setup", state.model_copy(update={field: True}))


def complete(db: Session, *, actor: User, ip_address: str | None) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SETUP_LOCK_KEY})
    state = get_state(db)
    if state.completed:
        raise SetupAlreadyCompleted("Setup has already been completed.")
    put_group(
        db,
        "setup",
        state.model_copy(update={"completed": True, "completed_at": utcnow().isoformat()}),
        actor=actor,
    )
    roots = int(db.scalar(select(func.count()).select_from(LibraryRoot)) or 0)
    audit.record(db, "setup.complete", actor=actor, ip_address=ip_address, details={"library_roots": roots})
