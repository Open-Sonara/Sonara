from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import EmailStr, Field, ValidationError, field_validator, model_validator

from sonara.models import AuthSession, Invite, User, UserPreferences
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.sound import EqSettings

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class RestrictionsOut(Schema):
    """Content restrictions: hide tracks tagged explicit, and/or only these library folders (empty = all)."""

    hide_explicit: bool = False
    library_root_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class UserOut(Schema):
    id: uuid.UUID
    username: str
    display_name: str
    email: str | None
    email_verified: bool
    is_active: bool
    roles: list[str]
    permissions: list[str]
    history_enabled: bool
    two_factor_enabled: bool
    password_set: bool
    restrictions: RestrictionsOut
    created_at: UTCDateTime
    last_login_at: UTCDateTime | None

    @classmethod
    def from_user(cls, user: User) -> UserOut:
        return cls(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            email_verified=user.email_verified,
            is_active=user.is_active,
            roles=user.role_codes,
            permissions=sorted(user.permission_codes),
            history_enabled=user.history_enabled,
            two_factor_enabled=user.two_factor_enabled,
            password_set=user.password_set,
            restrictions=RestrictionsOut.model_validate(
                {"hide_explicit": False, "library_root_ids": [], **(user.restrictions or {})}
            ),
            created_at=user.created_at,
            last_login_at=user.last_login_at,
        )


class UserRef(Schema):
    id: uuid.UUID
    username: str


class PreferencesIn(Schema):
    theme: Literal["dark", "light", "system"] = "dark"
    accent_color: str | None = None
    # An installed theme (GET /themes); None for Sonara's own colors. Left unchanged when not sent.
    theme_id: str | None = Field(default=None, max_length=64)
    streaming_quality: Literal["original", "lossless", "high", "standard", "data_saver", "custom"] = (
        "original"
    )
    custom_bitrate_kbps: int | None = Field(default=None, ge=32, le=512)
    # Phase 34: custom quality's codec (None: the server's), and the quality on remote connections (None: the same as
    # streaming_quality). Left unchanged when not sent.
    custom_codec: Literal["opus", "aac", "mp3"] | None = None
    remote_streaming_quality: (
        Literal["original", "lossless", "high", "standard", "data_saver", "custom"] | None
    ) = None
    remote_custom_bitrate_kbps: int | None = Field(default=None, ge=32, le=512)
    remote_custom_codec: Literal["opus", "aac", "mp3"] | None = None
    # IANA time zone (e.g. "Europe/Berlin") used for Rewind periods; left unchanged when not sent.
    timezone: str | None = Field(default=None, max_length=64)
    preferences: dict[str, Any] = Field(default_factory=dict)

    @field_validator("accent_color")
    @classmethod
    def _hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _HEX.fullmatch(value):
            raise ValueError("must be a #rrggbb color")
        return value.lower()

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError("unknown time zone") from exc
        return value

    @field_validator("preferences")
    @classmethod
    def _size(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        if len(json.dumps(value)) > 16_384:
            raise ValueError("must be at most 16 KB")
        return value

    @field_validator("preferences")
    @classmethod
    def _equalizer(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Phase 32: the default equalizer (``playback.eq``) is checked like presets and songs' own EQs."""
        playback = value.get("playback")
        if isinstance(playback, dict) and "eq" in playback:
            try:
                EqSettings.model_validate(playback["eq"])
            except ValidationError as exc:
                first = exc.errors()[0]
                where = ".".join(str(p) for p in ("playback", "eq", *first["loc"]))
                raise ValueError(f"{where}: {first['msg']}") from exc
        return value

    @field_validator("preferences")
    @classmethod
    def _quality_mode(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Phase 36: the playback mode (``playback.quality_mode``, one of ``quality.playback.ADAPTIVE_MODES``) and
        whether another asset of a recording may play when the preferred one can't be reached
        (``playback.alternate_assets``)."""
        from sonara.services.quality.playback import ADAPTIVE_MODES

        playback = value.get("playback")
        if not isinstance(playback, dict):
            return value
        if "quality_mode" in playback and playback["quality_mode"] not in ADAPTIVE_MODES:
            raise ValueError(f"playback.quality_mode: must be one of {', '.join(ADAPTIVE_MODES)}")
        if "alternate_assets" in playback and not isinstance(playback["alternate_assets"], bool):
            raise ValueError("playback.alternate_assets: must be true or false")
        return value

    @model_validator(mode="after")
    def _custom(self) -> PreferencesIn:
        if self.streaming_quality == "custom" and self.custom_bitrate_kbps is None:
            raise ValueError("custom_bitrate_kbps is required when streaming_quality is 'custom'")
        if self.streaming_quality != "custom":
            self.custom_bitrate_kbps = None
            self.custom_codec = None
        if self.remote_streaming_quality == "custom" and self.remote_custom_bitrate_kbps is None:
            raise ValueError(
                "remote_custom_bitrate_kbps is required when remote_streaming_quality is 'custom'"
            )
        if self.remote_streaming_quality != "custom":
            self.remote_custom_bitrate_kbps = None
            self.remote_custom_codec = None
        return self


class PreferencesOut(PreferencesIn):
    @field_validator("preferences")
    @classmethod
    def _equalizer(cls, value: dict[str, Any]) -> dict[str, Any]:
        return value  # checked when saved; what is stored is always returned

    @classmethod
    def from_model(cls, prefs: UserPreferences | None) -> PreferencesOut:
        if prefs is None:
            return cls()
        return cls(
            theme=prefs.theme,
            accent_color=prefs.accent_color,
            theme_id=prefs.theme_id,
            streaming_quality=prefs.streaming_quality,
            custom_bitrate_kbps=prefs.custom_bitrate_kbps,
            custom_codec=prefs.custom_codec,
            remote_streaming_quality=prefs.remote_streaming_quality,
            remote_custom_bitrate_kbps=prefs.remote_custom_bitrate_kbps,
            remote_custom_codec=prefs.remote_custom_codec,
            timezone=prefs.timezone,
            preferences=prefs.preferences or {},
        )


class SessionInfo(Schema):
    id: uuid.UUID
    expires_at: UTCDateTime


class ServerFeatures(Schema):
    """Server-wide switches the client needs to know about."""

    offline_downloads: bool
    webhooks: bool
    single_sign_on: bool
    # What POST /playback/events understands (2, Phase 43: times, coverage, source…, batches and diagnostics).
    # Clients send the newer fields only to servers that say so.
    playback_events: int = 1
    # Whether the Visualizer is on, for the server and for this person (Phase 44): the player's button needs to know at
    # once, before anything of it is loaded.
    visualizer: bool = False
    # Demo mode (SONARA_DEMO_MODE): whether this account is a temporary guest, when it's removed, and what
    # guests can't do (feature -> description). None when demo mode is off.
    demo: dict[str, Any] | None = None


class SessionResponse(Schema):
    user: UserOut
    preferences: PreferencesOut
    csrf_token: str
    session: SessionInfo
    token: str | None = None
    features: ServerFeatures | None = None  # as in GET /auth/me (demo guests learn it at once)


class MeResponse(Schema):
    user: UserOut
    preferences: PreferencesOut
    csrf_token: str
    session: SessionInfo
    features: ServerFeatures


class LoginIn(Schema):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    remember: bool = True
    issue_token: bool = False


class RegisterIn(Schema):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    invite_token: str | None = Field(default=None, max_length=256)
    issue_token: bool = False


class SetupAdminIn(Schema):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    setup_token: str | None = Field(default=None, max_length=256)


class PasswordChangeIn(Schema):
    # Not needed by accounts created through single sign-on that have never had a password.
    current_password: str = Field(default="", max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class SessionListItem(Schema):
    id: uuid.UUID
    user_agent: str | None
    ip_address: str | None
    created_at: UTCDateTime
    last_seen_at: UTCDateTime
    expires_at: UTCDateTime
    current: bool

    @classmethod
    def from_session(cls, session: AuthSession, current_id: uuid.UUID) -> SessionListItem:
        return cls(
            id=session.id,
            user_agent=session.user_agent,
            ip_address=str(session.ip_address) if session.ip_address else None,
            created_at=session.created_at,
            last_seen_at=session.last_seen_at,
            expires_at=session.expires_at,
            current=session.id == current_id,
        )


class MeUpdateIn(Schema):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    email: EmailStr | None = None
    history_enabled: bool | None = None


class UserCreateIn(Schema):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    roles: list[str] = Field(default_factory=lambda: ["user"], min_length=1, max_length=8)


class UserUpdateIn(Schema):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    email: EmailStr | None = None
    is_active: bool | None = None
    roles: list[str] | None = Field(default=None, min_length=1, max_length=8)
    password: str | None = Field(default=None, min_length=1, max_length=1024)
    restrictions: RestrictionsOut | None = None


class RoleOut(Schema):
    id: uuid.UUID  # Phase 34: role allowances name the role by id
    code: str
    name: str
    description: str
    permissions: list[str]


class InviteOut(Schema):
    id: uuid.UUID
    role: str
    email: str | None
    created_by: UserRef | None
    created_at: UTCDateTime
    expires_at: UTCDateTime
    used_at: UTCDateTime | None
    used_by: UserRef | None
    revoked_at: UTCDateTime | None
    status: Literal["pending", "used", "expired", "revoked"]

    @classmethod
    def from_invite(cls, invite: Invite, status: str) -> InviteOut:
        return cls(
            id=invite.id,
            role=invite.role.code,
            email=invite.email,
            created_by=UserRef(id=invite.created_by.id, username=invite.created_by.username)
            if invite.created_by
            else None,
            created_at=invite.created_at,
            expires_at=invite.expires_at,
            used_at=invite.used_at,
            used_by=UserRef(id=invite.used_by.id, username=invite.used_by.username)
            if invite.used_by
            else None,
            revoked_at=invite.revoked_at,
            status=status,
        )


class InviteCreateIn(Schema):
    role: Literal["admin", "library_manager", "user", "restricted"] = "user"
    email: EmailStr | None = None
    expires_in_hours: int = Field(default=72, ge=1, le=720)


class InviteCreatedOut(Schema):
    invite: InviteOut
    token: str
    path: str


class InviteClaimOut(Schema):
    """The account a claim invitation (Phase 38) takes over."""

    username: str
    display_name: str
    imported: bool


class InviteValidation(Schema):
    valid: bool
    role: str | None = None
    email: str | None = None
    expires_at: UTCDateTime | None = None
    claim: InviteClaimOut | None = None
