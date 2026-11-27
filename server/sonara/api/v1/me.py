from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy.exc import IntegrityError

from sonara.api.deps import DB, CurrentUser
from sonara.core.errors import BadRequest, Conflict
from sonara.models import UserPreferences
from sonara.schemas.accounts import MeUpdateIn, PreferencesIn, PreferencesOut, UserOut
from sonara.services import accounts

router = APIRouter(prefix="/me", tags=["me"])


@router.patch("", response_model=UserOut)
def update_me(body: MeUpdateIn, db: DB, user: CurrentUser) -> UserOut:
    fields = body.model_fields_set
    if not fields:
        raise BadRequest("No changes supplied.")
    if "display_name" in fields and body.display_name is not None:
        user.display_name = body.display_name.strip() or user.display_name
    if "email" in fields:
        user.email = accounts.normalize_email(str(body.email) if body.email else None)
    if "history_enabled" in fields and body.history_enabled is not None:
        user.history_enabled = body.history_enabled
    try:
        db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "That email address is already in use.", details={"fields": {"email": ["already in use"]}}
        ) from exc
    return UserOut.from_user(user)


@router.get("/preferences", response_model=PreferencesOut)
def get_preferences(user: CurrentUser) -> PreferencesOut:
    return PreferencesOut.from_model(user.preferences)


@router.put("/preferences", response_model=PreferencesOut)
def put_preferences(body: PreferencesIn, db: DB, user: CurrentUser) -> PreferencesOut:
    prefs = user.preferences
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        user.preferences = prefs
    prefs.theme = body.theme
    prefs.accent_color = body.accent_color
    prefs.streaming_quality = body.streaming_quality
    prefs.custom_bitrate_kbps = body.custom_bitrate_kbps
    prefs.preferences = body.preferences
    db.flush()
    return PreferencesOut.from_model(prefs)
