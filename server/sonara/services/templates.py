"""Templates: reusable configurations from the registry, copied into an account or the server settings.

A template (``template.json``) has a ``kind`` and ``content``; applying it validates the content with the same rules
as Sonara's own forms and creates something you then own and can change:

* ``layout`` — a saved workspace layout (``content`` is a layout config);
* ``smart_playlist`` — a smart playlist (``rules``, ``sort``, ``sort_direction``, ``limit_tracks``, ``limit_minutes``,
  ``description``); needs ``playlists.create``;
* ``widget`` — a Now Playing widget (``options``, ``allowed_domains``); needs ``library.stream``;
* ``organization`` — the library's folder template (``template``); administrators only;
* ``inbox_rules`` — Sonara Inbox rules added to the existing ones (``rules``); administrators only;
* ``workflow`` — a Sonara Flow workflow (``content`` is a portable workflow file, ``services/flow/portable.py``),
  created switched off and unpublished, with the same review as an import; needs ``flow.use``;
* ``collection_profile`` — a Sonara Collections monitoring profile (``content`` is a portable profile,
  ``services/collections/profiles.py``), created for you with automatic acquisition off and marked for review;
  needs ``collections.use``;
* ``collection`` — a collection definition (``content`` is a portable collection file,
  ``services/collections/portable.py``), created paused, with monitoring and acquisition off, for review; needs
  ``collections.use``;
* ``quality_profile`` — a Sonara Quality profile (``content`` is a portable quality profile,
  ``services/quality/profiles.py``), created as your own personal profile marked for review; needs ``quality.use``;
* ``migration_plan`` — a Sonara Migration plan preset (``content`` is a portable plan: categories, modes, matching,
  metadata and automation policies; ``services/migrate/templates.py``), created as a draft plan with no source, for
  you to finish in the Migration center; never holds credentials, URLs, paths or user ids; needs ``migration.use``;
* ``backup_policy`` — a Sonara Vault backup policy (``content`` is a portable policy,
  ``services/vault/policies_templates.py``: its rules and what kind of destinations it needs, never destinations,
  libraries, keys or credentials), created switched off and marked for review, its destinations chosen then; needs
  ``vault.manage``;
* ``blend_artwork`` — a design for the covers of Sonara Blends (``content`` is a portable design,
  ``services/blend/cover.py``: layout, pictures, colors and the name; no code, SVG or addresses), kept with your
  designs for you to choose in a Blend; needs ``blend.use``;
* ``insights_dashboard`` and ``insights_report`` — a dashboard or a report of Sonara Insights (``content`` is the file
  that exporting one gives, ``services/insights/portable.py``: music by name, nobody's ids), with a review of what isn't
  in this library; a report doesn't run by itself until it is turned on; need ``insights.use``;
* ``insights_card`` — how statistics cards look (``content`` is a portable design, ``services/insights/render/cards.py``:
  no code, SVG or addresses), kept with your card designs; needs ``insights.use``;
* ``visualizer_preset``, ``visualizer_collection``, ``visualizer_timeline`` and ``visualizer_overlay`` — a preset, a set of
  presets that take turns, a choreography and the layout of an overlay of Sonara Visualizer (``content`` is the file that
  exporting one gives; ``services/visualizer/templates.py``). An installed preset or collection knows where it came from, so
  a newer version can take its place and keep what you changed; need ``visualizer.use``.

Nothing in a template runs code (a visualizer preset can hold shader text for the browser's graphics driver, which Sonara
checks and never runs itself), and nothing is applied without a person asking.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from sonara.core.errors import BlendsDisabled, Forbidden, InsightsDisabled, ValidationFailed
from sonara.models import User
from sonara.services.modules import manifest as mf

KINDS = ("layout", "smart_playlist", "widget", "organization", "inbox_rules", "workflow", "collection_profile",
         "collection", "quality_profile", "migration_plan", "backup_policy", "blend_artwork", "insights_dashboard",
         "insights_report", "insights_card", "visualizer_preset", "visualizer_collection", "visualizer_timeline",
         "visualizer_overlay")  # fmt: skip
PERMISSIONS = {"layout": None, "smart_playlist": "playlists.create", "widget": "library.stream",
               "organization": "system.manage", "inbox_rules": "system.manage", "workflow": "flow.use",
               "collection_profile": "collections.use", "collection": "collections.use",
               "quality_profile": "quality.use", "migration_plan": "migration.use",
               "backup_policy": "vault.manage", "blend_artwork": "blend.use", "insights_dashboard": "insights.use",
               "insights_report": "insights.use", "insights_card": "insights.use",
               "visualizer_preset": "visualizer.use", "visualizer_collection": "visualizer.use",
               "visualizer_timeline": "visualizer.use", "visualizer_overlay": "visualizer.use"}  # fmt: skip


class TemplateManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(max_length=64)
    type: Literal["template"] = "template"
    kind: Literal["layout", "smart_playlist", "widget", "organization", "inbox_rules", "workflow", "collection_profile",
                  "collection", "quality_profile", "migration_plan", "backup_policy", "blend_artwork",
                  "insights_dashboard", "insights_report", "insights_card", "visualizer_preset",
                  "visualizer_collection", "visualizer_timeline", "visualizer_overlay"]  # fmt: skip
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(max_length=32)
    author: str = Field(default="", max_length=200)
    license: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=1000)
    sonara_api_version: str = "1"
    minimum_sonara_version: str = "1.0.0"
    maximum_sonara_version: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=10)  # the registry lists them as categories
    content: dict[str, Any]

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str]) -> list[str]:
        if any(not tag.strip() or len(tag) > 40 for tag in value):
            raise ValueError("tags of 1 to 40 characters")
        return value

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a reverse-DNS style id like io.github.someone.late-night")
        return value

    @field_validator("version", "minimum_sonara_version", "maximum_sonara_version")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not mf.SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value


def validate(data: Any) -> TemplateManifest:
    if not isinstance(data, dict):
        raise ValidationFailed({"template": ["a JSON object"]})
    try:
        manifest = TemplateManifest.model_validate(data)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            fields.setdefault("template." + ".".join(str(p) for p in err["loc"]), []).append(str(err["msg"]))
        raise ValidationFailed(fields) from exc
    problems = mf.requirements(manifest.sonara_api_version, manifest.minimum_sonara_version,
                               manifest.maximum_sonara_version)  # fmt: skip
    if problems:
        raise ValidationFailed({"template.minimum_sonara_version": problems})
    if manifest.kind == "workflow":
        from sonara.services.flow import portable

        portable.parse_file(manifest.content)  # a portable workflow file this server reads
    elif manifest.kind == "collection_profile":
        from sonara.services.collections import profiles

        profiles.parse_portable(manifest.content)  # a portable profile this server reads
    elif manifest.kind == "collection":
        from sonara.services.collections import portable as collection_portable

        collection_portable.parse_file(manifest.content)  # a portable collection file this server reads
    elif manifest.kind == "quality_profile":
        from sonara.services.quality import profiles as quality_profiles

        quality_profiles.parse_portable(manifest.content)  # a portable quality profile this server reads
    elif manifest.kind == "migration_plan":
        from sonara.services.migrate import templates as migration_templates

        migration_templates.validate_plan_template(
            manifest.content
        )  # a plan preset with nothing private in it
    elif manifest.kind == "backup_policy":
        from sonara.services.vault import policies_templates

        policies_templates.parse_portable(manifest.content)  # a portable backup policy this server reads
    elif manifest.kind == "blend_artwork":
        from sonara.services.blend import cover

        cover.parse(manifest.content)  # a cover design this server reads
    elif manifest.kind in ("insights_dashboard", "insights_report"):
        from sonara.services.insights import dashboards, reports
        from sonara.services.insights import portable as definitions

        file = definitions.read_file(manifest.content, manifest.kind.removeprefix("insights_"))
        read = dashboards.read_config if file.kind == "dashboard" else reports.read_config
        read(file.config, "template.content.config")  # widgets this server reads
    elif manifest.kind == "insights_card":
        from sonara.services.insights.render import cards

        cards.parse(manifest.content)  # a card design this server reads
    elif manifest.kind.startswith("visualizer_"):
        from sonara.services.visualizer import templates as visualizer_templates

        visualizer_templates.validate(
            manifest.kind, manifest.content
        )  # a file of the Visualizer this server reads
    return manifest


def facts(manifest: TemplateManifest) -> dict[str, Any] | None:
    """What somebody wants to know of a template of Sonara Visualizer before installing it: how much it flashes and moves and
    what a browser needs, worked out from the file. None for other kinds."""
    if not manifest.kind.startswith("visualizer_"):
        return None
    from sonara.services.visualizer import templates as visualizer_templates

    return visualizer_templates.facts(manifest.kind, manifest.content)


def can_apply(user: User, kind: str) -> bool:
    permission = PERMISSIONS[kind]
    return permission is None or user.has_permission(permission)


def apply(db: Session, user: User, manifest: TemplateManifest, *, name: str | None = None) -> dict[str, Any]:
    """Copy a template into the account (or the server settings). Returns what was created or changed."""
    if not can_apply(user, manifest.kind):
        raise Forbidden(
            f"Applying {manifest.kind.replace('_', ' ')} templates needs {PERMISSIONS[manifest.kind]}."
        )
    content, title = manifest.content, (name or manifest.name).strip()[:100] or manifest.name
    if manifest.kind == "workflow":
        from sonara.services import demo
        from sonara.services.flow import portable

        demo.refuse(user, "automations")
        workflow, review = portable.import_file(db, user, content, origin="template", name=title)
        return {"kind": "workflow", "workflow_id": str(workflow.id), "name": workflow.name, "review": review}
    if manifest.kind == "collection_profile":
        from sonara.services.collections import profiles

        profile, review = profiles.import_portable(db, user, content, origin="template", name=title)
        return {
            "kind": "collection_profile",
            "profile_id": str(profile.id),
            "name": profile.name,
            "review": review,
        }
    if manifest.kind == "collection":
        from sonara.services.collections import portable as collection_portable

        collection, review = collection_portable.import_file(db, user, content, origin="template", name=title)
        return {"kind": "collection", "collection_id": str(collection.id), "name": collection.name,
                "review": review}  # fmt: skip
    if manifest.kind == "quality_profile":
        from sonara.services.quality import profiles as quality_profiles

        quality_profile, review = quality_profiles.import_portable(
            db, user, content, origin="template", name=title
        )
        return {"kind": "quality_profile", "profile_id": str(quality_profile.id), "name": quality_profile.name,
                "review": review}  # fmt: skip
    if manifest.kind == "migration_plan":
        from sonara.services import demo
        from sonara.services.migrate import templates as migration_templates

        demo.refuse(user, "migration")
        plan = migration_templates.create_draft(db, user, content, name=title, ref=manifest.id)
        return {"kind": "migration_plan", "plan_id": str(plan.id), "name": plan.name}
    if manifest.kind == "backup_policy":
        from sonara.services import demo
        from sonara.services.vault import policies_templates

        demo.refuse(user, "vault")
        policy, review = policies_templates.import_portable(db, user, content, origin="template", name=title)
        return {"kind": "backup_policy", "policy_id": str(policy.id), "name": policy.name, "review": review}
    if manifest.kind == "blend_artwork":
        from sonara.services.blend import artwork
        from sonara.services.blend import config as blend_config

        if not blend_config.enabled(db):
            raise BlendsDisabled("Sonara Blend is turned off on this server.")
        design = artwork.save_design(db, user, content, name=title, ref=manifest.id)
        return {"kind": "blend_artwork", "design_id": str(design.id), "name": design.name}
    if manifest.kind in ("insights_dashboard", "insights_report", "insights_card"):
        return _insights(db, user, manifest, title)
    if manifest.kind.startswith("visualizer_"):
        from sonara.services.visualizer import templates as visualizer_templates

        return visualizer_templates.apply(db, user, manifest.kind, content, name=title, ref=manifest.id,
                                          version=manifest.version, published=manifest.name)  # fmt: skip
    if manifest.kind == "layout":
        from sonara.services import workspace

        layout = workspace.create_layout(db, user, name=title, preset=None, config=content, activate=False)
        return {"kind": "layout", "layout_id": str(layout.id), "name": layout.name}
    if manifest.kind == "smart_playlist":
        from sonara.services.discovery import smart

        config = smart.validate_config(db, rules=content.get("rules"), sort=str(content.get("sort") or "added"),
                                       sort_direction=str(content.get("sort_direction") or "desc"),
                                       limit_tracks=content.get("limit_tracks"), limit_minutes=content.get("limit_minutes"))  # fmt: skip
        playlist, _ = smart.create(db, user, name=title, description=str(content.get("description") or "")[:1000],
                                   folder_id=None, visibility="private", config=config)  # fmt: skip
        return {"kind": "smart_playlist", "playlist_id": str(playlist.id), "name": playlist.name}
    if manifest.kind == "widget":
        from sonara.services import demo, widgets

        demo.refuse(user, "public_sharing")  # widgets are public pages

        widget, _ = widgets.create(db, user, name=title, options=dict(content.get("options") or {}),
                                   allowed_domains=list(content.get("allowed_domains") or []))  # fmt: skip
        return {"kind": "widget", "widget_id": str(widget.id), "name": widget.name}
    from sonara.services.settings import InboxSettings, LibrarySettings, get_group, put_group

    if manifest.kind == "organization":
        current = get_group(db, "library", LibrarySettings)
        try:
            put_group(db, "library", {**current.model_dump(mode="json"), "organization_template": content.get("template")},
                      actor=user)  # fmt: skip
        except ValidationError as exc:
            raise ValidationFailed(
                {"template.content.template": [str(e["msg"]) for e in exc.errors()]}
            ) from exc
        return {"kind": "organization", "organization_template": content.get("template")}
    inbox = get_group(db, "inbox", InboxSettings).model_dump(mode="json")
    names = {r["name"] for r in inbox["rules"]}
    added = [r for r in content.get("rules") or [] if isinstance(r, dict) and r.get("name") not in names]
    try:
        put_group(db, "inbox", {**inbox, "rules": [*inbox["rules"], *added]}, actor=user)
    except ValidationError as exc:
        raise ValidationFailed({"template.content.rules": [str(e["msg"]) for e in exc.errors()]}) from exc
    return {"kind": "inbox_rules", "added": len(added)}


def _insights(db: Session, user: User, manifest: TemplateManifest, title: str) -> dict[str, Any]:
    from sonara.services import demo
    from sonara.services.insights import config, dashboards, preferences, reports
    from sonara.services.insights.query import engine

    if not config.enabled(db):
        raise InsightsDisabled("Sonara Insights is turned off on this server.", details={"reason": "server"})
    if not preferences.get(db, user).enabled:
        raise InsightsDisabled("You turned Sonara Insights off.", details={"reason": "person"})
    demo.refuse(user, "insights")
    content, origin = manifest.content, {"from": "template", "template": manifest.id}
    if manifest.kind == "insights_card":
        from sonara.services.insights import cards

        design = cards.save_design(db, user, content, name=title, ref=manifest.id)
        return {"kind": manifest.kind, "design_id": str(design.id), "name": design.name}
    ctx = engine.context(db, user)
    if manifest.kind == "insights_dashboard":
        dashboard, review = dashboards.import_file(ctx, content, name=title, origin=origin)
        assert dashboard is not None  # only a preview makes none
        return {
            "kind": manifest.kind,
            "dashboard_id": str(dashboard.id),
            "name": dashboard.name,
            "review": review,
        }
    report, review = reports.import_file(ctx, content, name=title)
    assert report is not None
    return {"kind": manifest.kind, "report_id": str(report.id), "name": report.name, "review": review}
