"""Themes installed on this server, and themes and templates from the Sonara registry."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, CurrentUser, require
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services import audit, templates, themes
from sonara.services.modules import registry

router = APIRouter(tags=["themes"])
Admin = Annotated[User, Depends(require("system.manage"))]
Viewer = Annotated[User, Depends(require("library.view"))]


class ThemeUploadIn(Schema):
    theme: dict[str, Any]


class ThemePatch(Schema):
    enabled: bool


class ReleaseIn(Schema):
    version: str | None = Field(default=None, max_length=32)


class ThemeInstallIn(ReleaseIn):
    # also install (register) the modules the theme requires from the registry; their permissions still wait
    # for an administrator's review
    with_requirements: bool = False


class ApplyIn(Schema):
    version: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=100)


@router.get("/themes")
def list_themes(db: DB, user: CurrentUser) -> dict[str, Any]:
    """Installed themes everyone can choose (administrators also see switched-off ones)."""
    admin = user.has_permission("system.manage")
    selected = user.preferences.theme_id if user.preferences else None
    return {
        "items": [themes.theme_json(t, db) for t in themes.list_themes(db, include_disabled=admin)],
        "selected": selected,
        "defaults": themes.components(None),  # Sonara's own variant of every part (the built-in theme)
    }


@router.post("/themes/check")
def check_theme(body: ThemeUploadIn, _: Admin) -> dict[str, Any]:
    """Validate a theme and report its contrast checks without installing it."""
    manifest = themes.validate(body.theme)
    return {"id": manifest.id, "name": manifest.name, "version": manifest.version,
            "contrast": themes.report({m: c.model_dump() for m, c in manifest.modes.items()})}  # fmt: skip


@router.post("/themes", status_code=status.HTTP_201_CREATED)
def upload_theme(body: ThemeUploadIn, db: DB, user: Admin, ip: ClientIP) -> dict[str, Any]:
    """Install a theme from its JSON (it replaces an installed theme with the same id)."""
    theme, action = themes.install(db, user, body.theme, source="upload")
    audit.record(db, "theme.upload", actor=user, target_type="theme", ip_address=ip,
                 details={"theme": theme.id, "version": theme.version, "action": action})  # fmt: skip
    return {"action": action, "theme": themes.theme_json(theme, db)}


@router.get("/themes/{theme_id}")
def get_theme(theme_id: str, db: DB, _: CurrentUser) -> dict[str, Any]:
    return themes.theme_json(themes.get(db, theme_id), db)


@router.patch("/themes/{theme_id}")
def update_theme(theme_id: str, body: ThemePatch, db: DB, user: Admin) -> dict[str, Any]:
    theme = themes.get(db, theme_id)
    if theme.enabled != body.enabled:
        from sonara.services.vault import revisions_config

        revisions_config.capture_theme(db, theme, user)
    theme.enabled = body.enabled
    db.flush()
    return themes.theme_json(theme, db)


@router.delete("/themes/{theme_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_theme(theme_id: str, db: DB, user: Admin, ip: ClientIP) -> Response:
    theme = themes.get(db, theme_id)
    db.delete(theme)
    audit.record(
        db, "theme.delete", actor=user, target_type="theme", ip_address=ip, details={"theme": theme_id}
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/registry")
def catalog(db: DB, user: Viewer) -> dict[str, Any]:
    """Themes and templates in the Sonara registry (modules: GET /modules/registry)."""
    return registry.catalog(db, registry.fetch_all(), user)


@router.get("/registry/themes/{theme_id}/preview")
def preview_theme(theme_id: str, db: DB, _: Admin, version: str | None = None) -> dict[str, Any]:
    """A theme release, downloaded and checked (not installed): its parts, contrast and required modules."""
    return registry.preview_theme(db, theme_id, version)


@router.post("/registry/themes/{theme_id}/install")
def install_theme(theme_id: str, body: ThemeInstallIn, db: DB, user: Admin) -> dict[str, Any]:
    """Install a theme; with ``with_requirements`` also the modules it requires (each then needs its permissions
    reviewed and to be enabled, as always)."""
    modules = (
        registry.install_requirements(db, user, theme_id, body.version) if body.with_requirements else []
    )
    theme, action = registry.install_theme(db, user, theme_id, body.version)
    return {"action": action, "theme": themes.theme_json(theme, db), "modules": modules}


@router.get("/registry/templates/{template_id}")
def get_template(template_id: str, db: DB, user: Viewer, version: str | None = None) -> dict[str, Any]:
    """A template release, downloaded and checked: what applying it would create."""
    manifest, found = registry.template(template_id, version)
    return {**manifest.model_dump(mode="json"), "official": bool(found["entry"]["official"]),
            "can_apply": templates.can_apply(user, manifest.kind), "manifest_sha256": found["digest"],
            "visualizer": templates.facts(manifest)}  # fmt: skip


@router.post("/registry/templates/{template_id}/apply", status_code=status.HTTP_201_CREATED)
def apply_template(
    template_id: str, body: ApplyIn, db: DB, user: CurrentUser, ip: ClientIP
) -> dict[str, Any]:
    manifest, found = registry.template(template_id, body.version)
    result = templates.apply(db, user, manifest, name=body.name)
    audit.record(db, "template.apply", actor=user, target_type="template", ip_address=ip,
                 details={"template": manifest.id, "version": manifest.version, "kind": manifest.kind,
                          "sha256": found["digest"]})  # fmt: skip
    return result
