"""Request bodies of Sonara Migration's routes (Phase 38; ``api/v1/migrate*.py``). Responses are the services' dicts
and dataclasses encoded as JSON (``api/migrate_common.out``); their shapes are in ``services/migrate/views.py``, each
service's ``out`` and ``docs/API.md``. Names follow ``Migration<Thing>In``.

Credentials arrive here once (``MigrationCredentialIn``), are stored encrypted by ``services/migrate/credentials.py``
and never come back: no response model has a secret field.

Every free-form JSON object in a body (source settings, plan policies, wizard step data, review data, follow-up
selections, export options) is capped at :data:`MAX_JSON` (64 KB serialized, as plans and templates are), and
credential ``extra`` values at 4,096 characters: bodies are untrusted input.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field

from sonara.schemas.common import Schema

MAX_JSON = 64 * 1024
EXTRA_VALUE_MAX = 4096


def _capped(value: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8")) > MAX_JSON:
        raise ValueError(f"at most {MAX_JSON // 1024} KB")
    return value


JsonObject = Annotated[dict[str, Any], AfterValidator(_capped)]
ExtraKey = Annotated[str, Field(max_length=255)]
ExtraValue = Annotated[str, Field(max_length=EXTRA_VALUE_MAX)]

CredentialKind = Literal["api_key", "token", "password", "oauth_ref"]
CredentialRemoval = Literal["never", "completion", "timestamp"]
SourceScope = Literal["personal", "server"]
PlanMode = Literal["simple", "advanced"]
MediaMode = Literal["zero_copy", "read_only", "copy", "move", "metadata_only", "reference_only", "cloud"]
PlaylistConflict = Literal["separate", "merge", "append", "replace", "skip", "ask"]
UserMappingAction = Literal["existing", "create", "historical", "exclude"]
PathStyle = Literal["posix", "windows", "unc", "s3"]
UnicodeForm = Literal["none", "nfc", "nfd"]
JobKindIn = Literal["import", "sync"]
JobStateIn = Literal["queued", "running", "pausing", "paused", "waiting", "ready", "completed", "completed_with_errors",
                     "failed", "cancelling", "cancelled", "rolling_back", "rolled_back"]  # fmt: skip
ReviewAction = Literal["confirm", "reject", "choose", "search", "keep_separate", "skip", "defer", "create_wishlist",
                       "correct_mapping", "retry", "dismiss"]  # fmt: skip
ExportScope = Literal["personal", "server"]
ExportFormat = Literal["json", "csv", "m3u8", "xspf", "bundle"]
# a Migration center page an OAuth sign-in comes back to (a path with an optional query; never another site)
RETURN_TO = r"^/migration(/[A-Za-z0-9_\-/]*)?(\?[A-Za-z0-9_\-=&%.]*)?$"


class MigrationCredentialIn(Schema):
    """A source's credential, sent once and stored encrypted (``remove_after`` left out: passwords are removed when
    the job that used them ends unless the server keeps them by default; other kinds are kept)."""

    kind: CredentialKind
    secret: str | None = Field(default=None, max_length=8192)
    extra: dict[ExtraKey, ExtraValue] | None = Field(default=None, max_length=20)
    ca_pem: str | None = Field(default=None, max_length=20_000)
    remove_after: CredentialRemoval | None = None
    expires_at: datetime | None = None


class MigrationSourceIn(Schema):
    """``POST /migration/sources``: connect a source (nothing is imported). ``base_url`` only for server sources
    (never with userinfo); ``upload_ids`` for export files; ``settings`` holds no secrets."""

    adapter: str = Field(min_length=1, max_length=160)
    name: str | None = Field(default=None, max_length=200)
    scope: SourceScope | None = None
    base_url: str | None = Field(default=None, max_length=2000)
    account_ref: str | None = Field(default=None, max_length=255)
    settings: JsonObject | None = None
    upload_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    provider_account_id: uuid.UUID | None = None
    storage_location_id: uuid.UUID | None = None
    library_root_id: uuid.UUID | None = None
    credential: MigrationCredentialIn | None = None


class MigrationSourcePatch(Schema):
    """``PATCH /migration/sources/{id}``: rename, change settings, the address, the account (until a migration from
    the source was approved), the files, the folder, the storage location or the credential (a new credential
    replaces the old one)."""

    name: str | None = Field(default=None, max_length=200)
    settings: JsonObject | None = None
    base_url: str | None = Field(default=None, max_length=2000)
    account_ref: str | None = Field(default=None, max_length=255)
    upload_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    storage_location_id: uuid.UUID | None = None
    library_root_id: uuid.UUID | None = None
    credential: MigrationCredentialIn | None = None


class MigrationAuthorizeIn(Schema):
    """``POST /migration/connections/{spotify|tidal}/authorize``: where the sign-in comes back to (a Migration center
    page, such as the wizard's draft; without it, the Integrations page)."""

    return_to: str | None = Field(default=None, max_length=500, pattern=RETURN_TO)


class MigrationPathMappingIn(Schema):
    source_prefix: str = Field(min_length=1, max_length=1000)
    style: PathStyle = "posix"
    case_insensitive: bool = False
    unicode_form: UnicodeForm = "none"
    library_root_id: uuid.UUID
    dest_prefix: str = Field(default="", max_length=1000)


class MigrationPathMappingsIn(Schema):
    """``PUT /migration/sources/{id}/path-mappings``: the whole list (the longest matching prefix wins, then the
    earliest)."""

    items: list[MigrationPathMappingIn] = Field(max_length=50)


class MigrationPlanIn(Schema):
    """``POST /migration/plans``: a draft plan for a source (the wizard's server-side draft)."""

    source_id: uuid.UUID
    name: str | None = Field(default=None, max_length=200)
    mode: PlanMode = "simple"
    categories: JsonObject | None = None
    media_mode: MediaMode | None = None
    matching: JsonObject | None = None
    metadata_policy: JsonObject | None = None
    playlist_conflict: PlaylistConflict = "separate"
    automation_policy: JsonObject | None = None
    sync: JsonObject | None = None
    template_ref: str | None = Field(default=None, max_length=200)
    wizard_step: str | None = Field(default=None, max_length=32)


class MigrationPlanPatch(Schema):
    """``PATCH /migration/plans/{id}``: any subset (validated like creation)."""

    name: str | None = Field(default=None, max_length=200)
    mode: PlanMode | None = None
    categories: JsonObject | None = None
    media_mode: MediaMode | None = None
    matching: JsonObject | None = None
    metadata_policy: JsonObject | None = None
    playlist_conflict: PlaylistConflict | None = None
    automation_policy: JsonObject | None = None
    sync: JsonObject | None = None
    template_ref: str | None = Field(default=None, max_length=200)
    wizard_step: str | None = Field(default=None, max_length=32)


class MigrationWizardStepIn(Schema):
    """``POST /migration/plans/{id}/wizard``: complete one wizard step (validated server-side)."""

    step: str = Field(min_length=1, max_length=32)
    data: JsonObject = Field(default_factory=dict)


class MigrationUserMappingIn(Schema):
    """``PUT /migration/plans/{id}/user-mappings``: where one source user's data goes (administrators confirm every
    row; never matched by username automatically)."""

    source_user_id: str = Field(min_length=1, max_length=255)
    action: UserMappingAction
    user_id: uuid.UUID | None = None
    source_user_name: str | None = Field(default=None, max_length=255)


class MigrationTemplateApplyIn(Schema):
    """``POST /migration/plans/{id}/template``: apply a plan preset (a ``migration_plan`` template's content)."""

    content: JsonObject
    ref: str | None = Field(default=None, max_length=200)


class MigrationJobIn(Schema):
    """``POST /migration/jobs``: a job from a plan, queued for its preview (202). Nothing is imported until approved."""

    plan_id: uuid.UUID
    kind: JobKindIn = "import"


class MigrationApproveIn(Schema):
    """``POST /migration/jobs/{id}/approve``: approve the preview the person saw (``preview_fingerprint``) and start
    (``start: false``: approved, waiting paused). Destructive steps need ``confirm_destructive``; ``allow_all``
    automation counts only when given here."""

    preview_fingerprint: str = Field(min_length=64, max_length=64)
    confirm_destructive: bool = False
    automation_policy: JsonObject | None = None
    start: bool = True


class MigrationFollowupIn(Schema):
    """``POST /migration/jobs/{id}/followup``: which held-back automations to run after the import."""

    selection: JsonObject = Field(default_factory=dict)


class MigrationReviewResolveIn(Schema):
    action: ReviewAction
    data: JsonObject | None = None


class MigrationReviewBulkIn(Schema):
    """``POST /migration/reviews/resolve``: one action for many compatible items."""

    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    action: ReviewAction
    data: JsonObject | None = None


class MigrationSyncIn(Schema):
    """``PUT /migration/plans/{id}/sync``: manual or scheduled one-way synchronization."""

    mode: Literal["manual", "scheduled"]
    interval_hours: int | None = Field(default=None, ge=1, le=24 * 30)


class MigrationExportIn(Schema):
    """``POST /migration/exports``: an export of your own data (``personal``) or, for administrators, server data."""

    scope: ExportScope = "personal"
    format: ExportFormat
    categories: list[str] = Field(min_length=1, max_length=30)
    options: JsonObject | None = None


class MigrationBundleIn(Schema):
    """``POST /migration/bundles``: a Sonara migration bundle of what you choose (an ``export_bundle`` job)."""

    categories: list[str] = Field(min_length=1, max_length=30)
    scope: ExportScope = "personal"
    options: JsonObject | None = None


__all__ = ["CredentialKind", "CredentialRemoval", "ExportFormat", "ExportScope", "JobKindIn", "JobStateIn",
           "MediaMode", "MigrationApproveIn", "MigrationBundleIn", "MigrationCredentialIn", "MigrationExportIn",
           "MigrationFollowupIn", "MigrationJobIn", "MigrationPathMappingIn", "MigrationPathMappingsIn",
           "MigrationPlanIn", "MigrationPlanPatch", "MigrationReviewBulkIn", "MigrationReviewResolveIn",
           "MigrationSourceIn", "MigrationSourcePatch", "MigrationSyncIn", "MigrationTemplateApplyIn",
           "MigrationUserMappingIn", "MigrationWizardStepIn", "PathStyle", "PlanMode", "PlaylistConflict",
           "ReviewAction", "SourceScope", "UnicodeForm", "UserMappingAction"]  # fmt: skip
