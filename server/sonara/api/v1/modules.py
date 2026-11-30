"""Modules (administration, extensions for everyone) and event webhooks (Phase 19)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import Response as RawResponse
from pydantic import Field, model_validator

from sonara.api.deps import DB, ClientIP, CurrentUser, no_demo, require
from sonara.api.v1 import modules_data
from sonara.core.errors import ValidationFailed
from sonara.models import Module, User, WebhookDelivery, WebhookSubscription
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import audit, hooks
from sonara.services.modules import assets as module_assets
from sonara.services.modules import directory_settings, extensions, registry
from sonara.services.modules import manifest as mf
from sonara.services.modules import service as svc

router = APIRouter(tags=["modules"])
router.include_router(modules_data.router)  # inbox uploads and analysis results from modules
Admin = Annotated[User, Depends(require("system.manage"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]


class ManifestIn(Schema):
    manifest: dict[str, Any] | None = None
    manifest_url: str | None = Field(default=None, max_length=1000)
    # registering: the secret the module was started with (SONARA_MODULE_SECRET), when it has one
    secret: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _one(self) -> ManifestIn:
        if (self.manifest is None) == (self.manifest_url is None):
            raise ValueError("send either manifest or manifest_url")
        return self

    def load(self) -> tuple[dict[str, Any], str]:
        if self.manifest_url:
            return svc.fetch_manifest(self.manifest_url), "url"
        assert self.manifest is not None
        return self.manifest, "manual"


class PermissionOut(Schema):
    id: str
    description: str
    status: str
    decided_at: UTCDateTime | None


class ModuleOut(Schema):
    id: str
    name: str
    description: str
    author: str
    license: str
    homepage: str | None
    repository: str | None
    version: str
    update_available: str | None
    runtime: str
    entrypoint: str | None
    manifest_url: str | None
    capabilities: list[dict[str, str]]
    status: str
    official: bool
    health: str
    health_checked_at: UTCDateTime | None
    health_detail: str | None
    last_error: str | None
    permissions: list[PermissionOut]
    events: list[str]
    warnings: list[str]
    problems: list[str]
    # what the manifest says about network access (Sonara can't enforce it: see note)
    network: dict[str, Any]
    enabled_at: UTCDateTime | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class ModuleDetailOut(ModuleOut):
    config_schema: dict[str, Any]
    config: dict[str, Any]
    frontend: dict[str, Any]
    provider: dict[str, Any] | None
    versions: list[dict[str, Any]]
    # custom component files: declared, stored, the version stored, why they couldn't be fetched, where from
    assets: dict[str, Any]


def _module(db: DB, module: Module, *, detail: bool = False) -> ModuleOut:
    try:
        parsed = mf.Manifest.model_validate(module.manifest)
        warnings, problems, network = mf.warnings(parsed), mf.compatibility(parsed), mf.network(parsed)
    except Exception:
        warnings, problems = [], ["The stored manifest is no longer valid; update the module."]
        network = {"required": True, "enforced": False, "note": mf.NETWORK_NOTE}
    perms = [PermissionOut(id=p.permission, description=mf.PERMISSIONS.get(p.permission, ("",))[0], status=p.status,
                           decided_at=p.decided_at) for p in svc.permissions(db, module.id)]  # fmt: skip
    base = {
        "id": module.id, "name": module.name, "description": module.description, "author": module.author, "license": module.license,
        "homepage": module.homepage, "repository": module.repository, "version": module.version,
        "update_available": module.update_available, "runtime": module.runtime, "entrypoint": module.entrypoint,
        "manifest_url": module.manifest_url,
        "capabilities": [{"id": c, "interface": mf.CAPABILITIES.get(c, "")} for c in module.capabilities],
        "status": module.status, "official": module.official, "health": module.health,
        "health_checked_at": module.health_checked_at, "health_detail": module.health_detail, "last_error": module.last_error,
        "permissions": perms, "events": list(module.manifest.get("events") or []), "warnings": warnings, "problems": problems,
        "network": network,
        "enabled_at": module.enabled_at, "created_at": module.created_at, "updated_at": module.updated_at,
    }  # fmt: skip
    if not detail:
        return ModuleOut(**base)
    from sqlalchemy import select

    from sonara.models import ModuleVersion

    versions = [{"version": v.version, "checksum": v.checksum, "source": v.source, "installed_at": v.installed_at}
                for v in db.scalars(select(ModuleVersion).where(ModuleVersion.module_id == module.id)
                                    .order_by(ModuleVersion.installed_at.desc()))]  # fmt: skip
    return ModuleDetailOut(**base, config_schema=module.manifest.get("config_schema") or {},
                           config=svc.config_values(db, module), frontend=module.manifest.get("frontend") or {},
                           provider=module.manifest.get("provider"), versions=versions,
                           assets=module_assets.status(db, module))  # fmt: skip


# --- what modules call ----------------------------------------------------------------------------------------


class AutomationEventIn(Schema):
    trigger: str = Field(min_length=1, max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict)
    user_id: uuid.UUID | None = None
    # when the event results from one of the module's workflow actions: that call's context.execution_id
    execution_id: uuid.UUID | None = None


@router.post("/modules/self/automation/events", status_code=status.HTTP_202_ACCEPTED)
def fire_automation_trigger(body: AutomationEventIn, db: DB, user: CurrentUser) -> dict[str, Any]:
    """Start workflows with one of the calling module's triggers (Sonara Flow; modules granted automation:triggers,
    with their service key). Rate-limited per module. See ``services/modules/automation.py``."""
    from sonara.services.modules import automation

    return automation.fire(db, user, trigger=body.trigger, payload=body.payload, user_id=body.user_id,
                           execution_id=body.execution_id)  # fmt: skip


# --- administration -------------------------------------------------------------------------------------------


@router.get("/modules", response_model=Items[ModuleOut])
def list_modules(db: DB, _: Admin) -> Items[ModuleOut]:
    return Items(items=[_module(db, m) for m in svc.list_all(db)])


@router.post("/modules/validate")
def validate_manifest(body: ManifestIn, _: Admin) -> dict[str, Any]:
    """Check a manifest without registering it: problems, warnings, requested permissions and capabilities."""
    data, _source = body.load()
    return svc.report(data)


@router.post("/modules", response_model=ModuleDetailOut, status_code=status.HTTP_201_CREATED)
def register_module(body: ManifestIn, db: DB, user: Admin) -> ModuleOut:
    """Register a running module by its manifest. It stays off until its permissions are reviewed and it's enabled."""
    data, source = body.load()
    module = svc.register(db, user, data, manifest_url=body.manifest_url, source=source, secret=body.secret)
    return _module(db, module, detail=True)


class RegistryInstallIn(Schema):
    version: str | None = Field(default=None, max_length=32)
    directory: Literal["registry", "official", "community"] | None = None


class DirectorySettingsIn(Schema):
    """A directory set on this page: its address (empty: off) and signing keys (empty: none)."""

    url: str | None = Field(default=None, max_length=1000)
    public_key: str | None = Field(default=None, max_length=1000)
    official_public_key: str | None = Field(default=None, max_length=1000)


@router.get("/modules/directories")
def module_directory_settings(db: DB, _: Admin) -> dict[str, Any]:
    """Where each module directory is, and whether it's set on this page or by the server's environment."""
    return directory_settings.listing(db)


@router.put("/modules/directories/{kind}")
def save_module_directory(
    kind: Literal["registry", "official", "community"], body: DirectorySettingsIn, db: DB, user: Admin
) -> dict[str, Any]:
    """Set a directory here, replacing its environment variables (an empty address turns it off)."""
    return directory_settings.save(db, kind, body.model_dump(exclude_unset=True), actor=user)


@router.delete("/modules/directories/{kind}")
def reset_module_directory(
    kind: Literal["registry", "official", "community"], db: DB, user: Admin
) -> dict[str, Any]:
    """Follow the directory's environment variables again."""
    return directory_settings.reset(db, kind, actor=user)


@router.get("/modules/registry")
def module_registry(db: DB, _: Admin) -> dict[str, Any]:
    """The module directories (official and community, if configured), with what is installed and which updates
    exist."""
    return registry.listing(db, registry.fetch_all())


@router.post("/modules/registry/refresh")
def refresh_module_registry(db: DB, _: Admin) -> dict[str, Any]:
    """Download the directories again and flag updates of installed modules (nothing is installed)."""
    states = registry.fetch_all(force=True)
    registry.flag_updates(db, states)
    return registry.listing(db, states)


@router.get("/modules/registry/{module_id}/preview")
def preview_from_registry(
    module_id: str,
    _: Admin,
    version: str | None = None,
    directory: Literal["registry", "official", "community"] | None = None,
) -> dict[str, Any]:
    """What a release asks for before installing it: the checked manifest's permissions, capabilities, events,
    warnings and compatibility. Nothing is registered."""
    return registry.preview(module_id, version, directory)


@router.post("/modules/registry/{module_id}/install")
def install_from_registry(module_id: str, body: RegistryInstallIn, db: DB, user: Admin) -> dict[str, Any]:
    """Install a release from a directory, or move an installed module to it, after checking the manifest's
    checksum (and signature). The module stays off until its permissions are reviewed and it's enabled."""
    module, action = registry.install(db, user, module_id, body.version, body.directory)
    return {"action": action, "module": _module(db, module, detail=True).model_dump(mode="json")}


@router.get("/modules/extensions")
def module_extensions(db: DB, user: CurrentUser) -> dict[str, Any]:
    """User-interface extensions of enabled modules that you may see (sidebar, cards, actions, fields, themes…)."""
    return {"items": extensions.for_user(db, user)}


@router.get("/modules/fields/{entity_type}/{entity_id}")
def module_fields(entity_type: Literal["track", "album", "artist"], entity_id: uuid.UUID, db: DB,
                  user: Annotated[User, Depends(require("library.view"))]) -> dict[str, Any]:  # fmt: skip
    return {"items": extensions.fields_for(db, user, entity_type, entity_id)}


class FieldIn(Schema):
    value: str | None = Field(default=None, max_length=2000)


@router.put(
    "/modules/{module_id}/fields/{field_id}/{entity_type}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT
)
def set_module_field(module_id: str, field_id: str, entity_type: Literal["track", "album", "artist"],
                     entity_id: uuid.UUID, body: FieldIn, db: DB, user: Editor) -> Response:  # fmt: skip
    extensions.set_field(db, user, module_id, field_id, entity_type, entity_id, body.value)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/modules/{module_id}", response_model=ModuleDetailOut)
def get_module(module_id: str, db: DB, _: Admin) -> ModuleOut:
    return _module(db, svc.get(db, module_id), detail=True)


class DecisionIn(Schema):
    grant: list[str] = Field(default_factory=list, max_length=20)
    deny: list[str] = Field(default_factory=list, max_length=20)


@router.post("/modules/{module_id}/permissions", response_model=ModuleDetailOut)
def decide_permissions(module_id: str, body: DecisionIn, db: DB, user: Admin) -> ModuleOut:
    if set(body.grant) & set(body.deny):
        raise ValidationFailed({"grant": ["a permission can't be granted and denied at once"]})
    module = svc.get(db, module_id)
    svc.decide(db, user, module, grant=body.grant, deny=body.deny)
    return _module(db, module, detail=True)


@router.post("/modules/{module_id}/enable")
def enable_module(module_id: str, db: DB, user: Admin) -> dict[str, Any]:
    module = svc.get(db, module_id)
    warning = svc.enable(db, user, module)
    return {"module": _module(db, module, detail=True).model_dump(mode="json"), "warning": warning}


@router.post("/modules/{module_id}/disable", response_model=ModuleDetailOut)
def disable_module(module_id: str, db: DB, user: Admin) -> ModuleOut:
    module = svc.get(db, module_id)
    svc.disable(db, user, module)
    return _module(db, module, detail=True)


@router.put("/modules/{module_id}/config")
def configure_module(module_id: str, values: dict[str, Any], db: DB, user: Admin) -> dict[str, Any]:
    config, warning = svc.configure(db, user, svc.get(db, module_id), values)
    return {"config": config, "warning": warning}


@router.post("/modules/{module_id}/reload")
def reload_module(module_id: str, db: DB, user: Admin) -> dict[str, Any]:
    return svc.reload(db, user, svc.get(db, module_id))


@router.post("/modules/{module_id}/update", response_model=ModuleDetailOut)
def update_module(module_id: str, body: ManifestIn, db: DB, user: Admin) -> ModuleOut:
    module = svc.get(db, module_id)
    data, source = body.load()
    return _module(db, svc.update(db, user, module, data, source=source), detail=True)


@router.post("/modules/{module_id}/health")
def check_module_health(module_id: str, db: DB, _: Admin) -> dict[str, Any]:
    module = svc.get(db, module_id)
    return {"health": svc.check_health(db, module), "detail": module.health_detail}


class SecretIn(Schema):
    secret: str = Field(min_length=1, max_length=200)


@router.put("/modules/{module_id}/secret")
def set_module_secret(module_id: str, body: SecretIn, db: DB, user: Admin) -> dict[str, Any]:
    """Use the secret the module was started with (``SONARA_MODULE_SECRET``) for every request to it. An enabled
    module is activated again with it."""
    return {"warning": svc.set_secret(db, user, svc.get(db, module_id), body.secret)}


@router.get("/modules/{module_id}/connection")
def module_connection(module_id: str, db: DB, user: Admin, ip: ClientIP) -> dict[str, Any]:
    """The module's API key and signing secret, to copy into its environment (recorded in the audit log)."""
    module = svc.get(db, module_id)
    audit.record(db, "module.connection_viewed", actor=user, target_type="module", ip_address=ip,
                 details={"module": module.id})  # fmt: skip
    return svc.connection(db, module)


class LogOut(Schema):
    kind: str
    status: str
    detail: str | None
    duration_ms: int | None
    created_at: UTCDateTime


@router.get("/modules/{module_id}/logs", response_model=Items[LogOut])
def module_logs(
    module_id: str, db: DB, _: Admin, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> Items[LogOut]:
    module = svc.get(db, module_id)
    return Items(items=[LogOut(kind=r.kind, status=r.status, detail=r.detail, duration_ms=r.duration_ms,
                               created_at=r.created_at) for r in svc.logs(db, module, limit=limit)])  # fmt: skip


class DeliveryOut(Schema):
    id: uuid.UUID
    event_id: str
    event_type: str
    status: str
    attempts: int
    response_status: int | None
    error: str | None
    duration_ms: int | None
    next_attempt_at: UTCDateTime | None
    created_at: UTCDateTime
    delivered_at: UTCDateTime | None

    @classmethod
    def from_row(cls, d: WebhookDelivery) -> DeliveryOut:
        return cls(id=d.id, event_id=d.event_id, event_type=d.event_type, status=d.status, attempts=d.attempts,
                   response_status=d.response_status, error=d.error, duration_ms=d.duration_ms,
                   next_attempt_at=d.next_attempt_at, created_at=d.created_at, delivered_at=d.delivered_at)  # fmt: skip


@router.get("/modules/{module_id}/deliveries", response_model=Items[DeliveryOut])
def module_deliveries(module_id: str, db: DB, _: Admin,
                      limit: Annotated[int, Query(ge=1, le=200)] = 50) -> Items[DeliveryOut]:  # fmt: skip
    svc.get(db, module_id)
    return Items(
        items=[DeliveryOut.from_row(d) for d in hooks.deliveries(db, module_id=module_id, limit=limit)]
    )


@router.delete("/modules/{module_id}", status_code=status.HTTP_204_NO_CONTENT)
def unregister_module(module_id: str, db: DB, user: Admin, remove_data: bool = False) -> Response:
    svc.unregister(db, user, svc.get(db, module_id), remove_data=remove_data)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- extensions -----------------------------------------------------------------------------------------------


@router.get("/modules/{module_id}/ui/{source:path}")
def module_ui(module_id: str, source: str, db: DB, user: CurrentUser) -> dict[str, Any]:
    """A page, card or panel of a module (declarative blocks only)."""
    return extensions.ui(db, user, module_id, "/" + source)


@router.get("/modules/{module_id}/slots/{item_id}")
def module_slot(
    module_id: str,
    item_id: str,
    db: DB,
    user: CurrentUser,
    track_id: uuid.UUID | None = None,
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    playlist_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Content a module puts in one of the web app's places, for that place's context (exactly one of the ids,
    or none: see the slot list in MODULES.md)."""
    given = {"track_id": track_id, "album_id": album_id, "artist_id": artist_id, "playlist_id": playlist_id}
    return extensions.slot(db, user, module_id, item_id, given)


@router.get("/modules/{module_id}/markers/{item_id}")
def module_markers(
    module_id: str, item_id: str, track_id: uuid.UUID, db: DB, user: CurrentUser
) -> dict[str, Any]:
    """Marks and ranges on the seek bar for the track being played."""
    return extensions.markers(db, user, module_id, item_id, track_id)


@router.get("/modules/{module_id}/ui-assets/{token}/{path:path}", include_in_schema=True)
def module_asset(module_id: str, token: str, path: str, db: DB) -> RawResponse:
    """A file of a module's custom components, served in a sandbox (no sign-in: the address carries a token that
    changes daily; get current addresses from ``GET /modules/extensions``)."""
    data, content_type = module_assets.serve(db, module_id, token, path)
    return RawResponse(data, media_type=content_type, headers=module_assets.HEADERS)


class ActionIn(Schema):
    target_type: Literal["track", "album", "artist", "playlist"] | None = None
    target_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    value: str | None = Field(default=None, max_length=2000)


@router.post("/modules/{module_id}/actions/{action_id}")
def module_action(
    module_id: str, action_id: str, body: ActionIn, db: DB, user: CurrentUser
) -> dict[str, Any]:
    return extensions.action(db, user, module_id, action_id, target_type=body.target_type, target_ids=body.target_ids,
                             value=body.value)  # fmt: skip


class SharingIn(Schema):
    share_activity: bool


@router.get("/me/module-sharing")
def get_sharing(db: DB, user: CurrentUser) -> dict[str, bool]:
    return {"share_activity": hooks.shares_activity(db, user.id)}


@router.put("/me/module-sharing")
def set_sharing(body: SharingIn, db: DB, user: CurrentUser) -> dict[str, bool]:
    """Let modules receive your listening activity (playback, playlists, Rewind, discovery). Off by default."""
    return {"share_activity": hooks.set_sharing(db, user, body.share_activity)}


# --- event webhooks -------------------------------------------------------------------------------------------


class EventWebhookOut(Schema):
    id: uuid.UUID
    name: str
    url_hint: str
    event_types: list[str]
    enabled: bool
    failures: int
    last_status: str | None
    last_error: str | None
    last_delivery_at: UTCDateTime | None
    created_at: UTCDateTime
    secret: str | None = None  # only when created

    @classmethod
    def from_row(cls, s: WebhookSubscription, secret: str | None = None) -> EventWebhookOut:
        return cls(id=s.id, name=s.name, url_hint=s.url_hint, event_types=s.event_types, enabled=s.enabled,
                   failures=s.failures, last_status=s.last_status, last_error=s.last_error,
                   last_delivery_at=s.last_delivery_at, created_at=s.created_at, secret=secret)  # fmt: skip


class EventWebhookIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=8, max_length=2000)
    event_types: list[str] = Field(min_length=1, max_length=30)


class EventWebhookUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=8, max_length=2000)
    event_types: list[str] | None = Field(default=None, min_length=1, max_length=30)
    enabled: bool | None = None


@router.get("/me/event-webhooks/events")
def webhook_events(user: CurrentUser) -> dict[str, Any]:
    """Event types you can subscribe to."""
    return {"items": [{"type": e, "scope": mf.HOOK_EVENTS[e][0]} for e in hooks.allowed_events(user)]}


@router.get("/me/event-webhooks", response_model=Items[EventWebhookOut])
def list_event_webhooks(db: DB, user: CurrentUser) -> Items[EventWebhookOut]:
    return Items(items=[EventWebhookOut.from_row(s) for s in hooks.list_subscriptions(db, user)])


@router.post(
    "/me/event-webhooks",
    response_model=EventWebhookOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(no_demo("outbound"))],
)
def create_event_webhook(body: EventWebhookIn, db: DB, user: CurrentUser) -> EventWebhookOut:
    """Create an event webhook. The signing secret is shown once."""
    sub, secret = hooks.create_subscription(
        db, user, name=body.name, url=body.url, event_types=body.event_types
    )
    return EventWebhookOut.from_row(sub, secret)


@router.patch(
    "/me/event-webhooks/{sub_id}", response_model=EventWebhookOut, dependencies=[Depends(no_demo("outbound"))]
)
def update_event_webhook(
    sub_id: uuid.UUID, body: EventWebhookUpdate, db: DB, user: CurrentUser
) -> EventWebhookOut:
    sub = hooks.update_subscription(
        db, user, hooks.get_subscription(db, user, sub_id), body.model_dump(exclude_unset=True)
    )
    return EventWebhookOut.from_row(sub)


@router.delete("/me/event-webhooks/{sub_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event_webhook(sub_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    hooks.delete_subscription(db, hooks.get_subscription(db, user, sub_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/me/event-webhooks/{sub_id}/test", dependencies=[Depends(no_demo("outbound"))])
def test_event_webhook(sub_id: uuid.UUID, db: DB, user: CurrentUser) -> dict[str, Any]:
    ok, status_code, error = hooks.test_subscription(db, hooks.get_subscription(db, user, sub_id))
    return {"ok": ok, "status": status_code, "error": error}


@router.get("/me/event-webhooks/{sub_id}/deliveries", response_model=Items[DeliveryOut])
def event_webhook_deliveries(sub_id: uuid.UUID, db: DB, user: CurrentUser,
                             limit: Annotated[int, Query(ge=1, le=200)] = 50) -> Items[DeliveryOut]:  # fmt: skip
    sub = hooks.get_subscription(db, user, sub_id)
    return Items(
        items=[DeliveryOut.from_row(d) for d in hooks.deliveries(db, subscription_id=sub.id, limit=limit)]
    )
