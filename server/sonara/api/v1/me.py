from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Response, status
from sqlalchemy.exc import IntegrityError

from sonara.api.deps import DB, ClientIP, CurrentUser
from sonara.core.errors import BadRequest, Conflict
from sonara.models import UserPreferences
from sonara.schemas.accounts import MeUpdateIn, PreferencesIn, PreferencesOut, UserOut
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import accounts, demo, hooks, sound
from sonara.services.quality import playback as quality_playback

router = APIRouter(prefix="/me", tags=["me"])


@router.patch("", response_model=UserOut)
def update_me(body: MeUpdateIn, db: DB, user: CurrentUser) -> UserOut:
    fields = body.model_fields_set
    if not fields:
        raise BadRequest("No changes supplied.")
    if "display_name" in fields and body.display_name is not None:
        user.display_name = body.display_name.strip() or user.display_name
    if "email" in fields:
        email = accounts.normalize_email(str(body.email) if body.email else None)
        if email != user.email:
            demo.refuse(user, "account")
            user.email, user.email_verified = email, False  # self-asserted until an administrator sets it
    if "history_enabled" in fields and body.history_enabled is not None:
        if user.history_enabled != body.history_enabled:
            hooks.preference_changed(db, user.id, "account", {"history_enabled": user.history_enabled},
                                     {"history_enabled": body.history_enabled})  # fmt: skip
            from sonara.services.timemachine import coverage as timemachine_coverage

            # Phase 41: Time Machine records collection pauses (coverage says when history wasn't collected)
            timemachine_coverage.record_pause(db, user.id, enabled=body.history_enabled)
            from sonara.services.blend import taste

            taste.mark_stale(db, user.id)  # Phase 42: taste profiles for Blends say when history is paused
        user.history_enabled = body.history_enabled
    try:
        db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "That email address is already in use.", details={"fields": {"email": ["already in use"]}}
        ) from exc
    return UserOut.from_user(user)


class IdentityOut(Schema):
    id: uuid.UUID
    provider: str
    issuer: str
    email: str | None
    created_at: UTCDateTime
    last_login_at: UTCDateTime | None


@router.get("/identities", response_model=Items[IdentityOut])
def list_identities(db: DB, user: CurrentUser) -> Items[IdentityOut]:
    """Identity-provider accounts linked for single sign-on."""
    from sonara.services import oidc

    return Items(items=[IdentityOut(id=i.id, provider=i.provider, issuer=i.issuer, email=i.email,
                                    created_at=i.created_at, last_login_at=i.last_login_at)
                        for i in oidc.identities(db, user)])  # fmt: skip


@router.delete("/identities/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
def unlink_identity(identity_id: uuid.UUID, db: DB, user: CurrentUser, ip: ClientIP) -> Response:
    from sonara.services import oidc

    oidc.unlink(db, user, identity_id, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


ActivityKey = Literal[
    "downloads",
    "scans",
    "imports",
    "subscriptions",
    "inbox",
    "compilations",
    "automations",
    "backups",
    "storage",
]


class ActivitySectionOut(Schema):
    key: ActivityKey
    running: int
    queued: int
    waiting: int
    attention: int
    failed_recent: int
    finished_recent: int
    current: str | None
    current_detail: str | None
    progress: float | None
    items_done: int | None
    paused: bool
    last_finished_at: UTCDateTime | None


class ActivityOut(Schema):
    active: int
    attention: int
    sections: list[ActivitySectionOut]


@router.get("/activity", response_model=ActivityOut)
def get_activity(db: DB, user: CurrentUser) -> ActivityOut:
    """What runs in the background that this person may see: downloads, scans, imports, syncs, automations…"""
    from sonara.services import activity

    return ActivityOut.model_validate(activity.summary(db, user))


# Preference keys other endpoints own; PUT /me/preferences keeps what's stored for them (a stale copy can't clobber
# them): PUT /me/module-sharing, search history, PUT /me/collection-preferences and digest frequencies (Phase 35),
# Quality's personal profile and notification choices (Phase 36, WX14), PUT /watch/preferences (Phase 37),
# PUT /me/history/imported (Phase 38: what imported listening history counts for), PUT /timemachine/preferences
# (Phase 41), PUT /blends/preferences (Phase 42), PUT /insights/preferences (Phase 43), PATCH /visualizer/settings
# (Phase 44).
SERVER_MANAGED = (
    "modules",
    "recent_searches",
    "collections",
    "notification_frequency",
    "quality",
    "quality_notifications",
    "watch",
    "history",
    "timemachine",
    "blend",
    "insights",
    "visualizer",
)


@router.get("/preferences", response_model=PreferencesOut)
def get_preferences(user: CurrentUser) -> PreferencesOut:
    return PreferencesOut.from_model(user.preferences)


def _preference_snapshot(prefs: UserPreferences | None) -> dict[str, object]:
    """Setting name -> value, for telling which ones changed (``user.preference_changed`` carries names only)."""
    if prefs is None:
        return {}
    out: dict[str, object] = {name: getattr(prefs, name) for name in ("theme", "accent_color", "streaming_quality",
                                                                      "custom_bitrate_kbps", "timezone", "theme_id",
                                                                      "custom_codec", "remote_streaming_quality",
                                                                      "remote_custom_bitrate_kbps",
                                                                      "remote_custom_codec")}  # fmt: skip
    out.update(
        (f"preferences.{k}", v) for k, v in (prefs.preferences or {}).items() if k not in SERVER_MANAGED
    )
    return out


@router.put("/preferences", response_model=PreferencesOut)
def put_preferences(body: PreferencesIn, db: DB, user: CurrentUser) -> PreferencesOut:
    prefs = user.preferences
    before = _preference_snapshot(prefs)
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        user.preferences = prefs
    prefs.theme = body.theme
    prefs.accent_color = body.accent_color
    prefs.streaming_quality = body.streaming_quality
    prefs.custom_bitrate_kbps = body.custom_bitrate_kbps
    # Phase 34 fields: older clients send the whole object without them, which keeps what's stored.
    sent = body.model_fields_set
    if "custom_codec" in sent or body.streaming_quality != "custom":
        prefs.custom_codec = body.custom_codec
    if "remote_streaming_quality" in sent:
        prefs.remote_streaming_quality = body.remote_streaming_quality
        prefs.remote_custom_bitrate_kbps = body.remote_custom_bitrate_kbps
        prefs.remote_custom_codec = body.remote_custom_codec
    # Keys other endpoints manage (module sharing, recent searches) can't be overwritten from a stale copy.
    kept = {k: v for k, v in (prefs.preferences or {}).items() if k in SERVER_MANAGED}
    incoming = sound.keep_default_eq(prefs.preferences, body.preferences)  # older players can't drop the EQ
    incoming = quality_playback.keep_mode(prefs.preferences, incoming)  # nor the playback mode (Phase 36)
    prefs.preferences = {**{k: v for k, v in incoming.items() if k not in SERVER_MANAGED}, **kept}
    if "timezone" in body.model_fields_set and body.timezone != prefs.timezone:
        from sonara.services.insights import report_schedule
        from sonara.services.timemachine import aggregates as timemachine_aggregates

        # Phase 41: Time Machine's rollups are per local day: rebuild them in the new time zone
        timemachine_aggregates.invalidate(db, user.id, everything=True)
        prefs.timezone = body.timezone
        db.flush()
        report_schedule.sync_person(db, user.id)  # Phase 43: scheduled reports run by the person's clock
    if "theme_id" in body.model_fields_set and body.theme_id != prefs.theme_id:
        # an unchanged choice is kept even if the theme was switched off since (clients may send the whole object)
        from sonara.services import themes

        prefs.theme_id = themes.usable(db, body.theme_id).id if body.theme_id else None
    db.flush()
    hooks.preference_changed(db, user.id, "general", before, _preference_snapshot(prefs))
    return PreferencesOut.from_model(prefs)
