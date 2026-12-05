"""WS: community module target types (manifest ``watch_targets``; permission ``watch:targets``, capability
``watch_targets``; see ``docs/module-protocol-v1.json``). A module declares target types (key, label, fields,
minimum interval); a person creates a target of kind ``module`` with ``module_type`` ``<module id>:<key>``; the
module provider's ``watch_check`` operation receives ``{type, filters, since, cursor}`` and returns ``{items,
cursor}`` with at most ``MAX_WATCH_ITEMS`` items of the declared kinds. Items are validated, passed through
``core/text.plain_text`` and recorded as change events (``source_kind`` module); requests count against the
module provider's budget. A module never receives who the person is.

A type is offered while its module is enabled, its ``watch:targets`` permission is granted and its provider has the
``watch_targets`` capability. The same fields of the same type are one reference (``<type key>:<SHA-256 of the
canonical fields>``) however many people watch them, checked no more often than the type's
``min_interval_minutes``. What an item says is the module's claim: everything is recorded as ``unconfirmed``; a
release names a release group only when the catalog already has its MusicBrainz id, a recording becomes an external
recording (offered like a search result), the rest are announcements. An item's ``url`` is never fetched or kept.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import ExternalCatalogReference, Module, MonitoringTarget, ReleaseGroup, User
from sonara.providers.catalog.base import ExternalTrack, ProviderError
from sonara.services.watch import changes, clock, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import ReferenceKey, RequestBudget, item_key

PERMISSION, CAPABILITY = "watch:targets", "watch_targets"


def types(db: Session) -> list[dict[str, Any]]:
    """Installed and enabled modules' target types: ``[{module_type, module_id, key, label, description, fields,
    min_interval_minutes}]``."""
    from sonara.services.modules import service

    out: list[dict[str, Any]] = []
    for module in db.scalars(select(Module).where(Module.status == "enabled").order_by(Module.name)):
        manifest = module.manifest or {}
        specs = manifest.get("watch_targets") or []
        capabilities = (manifest.get("provider") or {}).get("capabilities") or []
        if not specs or CAPABILITY not in capabilities or PERMISSION not in service.granted(db, module.id):
            continue
        for spec in specs:
            if not isinstance(spec, dict) or not spec.get("key"):
                continue
            out.append({"module_type": f"{module.id}:{spec['key']}", "module_id": module.id,
                        "module_name": plain_text(module.name, 100), "key": spec["key"],
                        "label": plain_text(spec.get("label"), 100) or spec["key"],
                        "description": plain_text(spec.get("description"), 300),
                        "fields": dict(spec.get("fields") or {}),
                        "min_interval_minutes": int(spec.get("min_interval_minutes") or 360)})  # fmt: skip
    return out


def _type(db: Session, module_type: str | None) -> dict[str, Any]:
    found = next((t for t in types(db) if t["module_type"] == module_type), None)
    if found is None:
        raise ValidationFailed({"module_type": ["no enabled module offers this kind of target"]})
    return found


def validate_filters(db: Session, module_type: str, filters: dict[str, Any]) -> dict[str, Any]:
    """Filters checked against the type's declared fields (ValidationFailed per field)."""
    from sonara.services.modules import service

    spec = _type(db, module_type)
    fields: dict[str, dict[str, Any]] = spec["fields"]
    errors = {
        f"filters.{k}": ["not a field of this kind of target"] for k in sorted(set(filters) - set(fields))
    }
    out: dict[str, Any] = {}
    for name, field_spec in fields.items():
        value = filters.get(name, field_spec.get("default"))
        problem = service.check_value(field_spec, value)
        if problem:
            errors[f"filters.{name}"] = [problem]
        elif value is not None:
            out[name] = value
    if errors:
        raise ValidationFailed(errors)
    return dict(sorted(out.items()))


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"module_type"}``; ``filters``: the type's fields."""
    from sonara.providers.catalog.module import provider_id

    module_type = str(subject.get("module_type") or "")
    spec = _type(db, module_type)
    clean = validate_filters(db, module_type, filters)
    canonical = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    shown = ", ".join(
        plain_text(v, 60) for v in clean.values() if isinstance(v, str | int | float) and str(v)
    )
    name = plain_text(f"{spec['label']}: {shown}" if shown else spec["label"], 300)
    return TargetDraft(kind="module", name=name, module_type=module_type,
                       reference=ReferenceKey(provider_id(spec["module_id"]), "module", f"{spec['key']}:{digest}"),
                       filters=clean, reference_name=name, min_interval_minutes=spec["min_interval_minutes"],
                       reference_details={"module_type": module_type, "filters": clean})  # fmt: skip


def _group(db: Session, mbid: str | None) -> ReleaseGroup | None:
    try:
        value = uuid.UUID(str(mbid)) if mbid else None
    except ValueError:
        return None
    if value is None:
        return None
    return db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_release_group_id == value))


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Call the module's ``watch_check`` once for the reference; record validated items; returns new matches."""
    from sonara.providers.catalog import registry
    from sonara.services.external_discovery import engine

    details = dict(ref.details or {})
    module_type = str(details.get("module_type") or (targets_[0].module_type if targets_ else "") or "")
    if ":" not in module_type:
        raise NotFound("The module target type is unknown.")
    provider = registry.get(ref.provider)
    if provider is None or not hasattr(provider, "watch_check"):
        raise ProviderError("The module that checks this target isn't enabled any more.")
    if not budget.spend(ref.provider):
        raise targets.Deferred()
    key = module_type.split(":", 1)[1]
    items, cursor = provider.watch_check(key, dict(details.get("filters") or {}), since=details.get("since"),
                                         cursor=details.get("cursor"))  # fmt: skip
    found: list[targets.Match] = []
    for item in items:
        # no addresses in what reaches change events, Inbox items, hook payloads and notifications (5.12)
        item = {**item, **{k: targets.without_links(item.get(k), 300) or None
                           for k in ("title", "artist", "release_title")}}  # fmt: skip
        if not item["title"]:
            continue
        kind = item["kind"]
        group = _group(db, item.get("musicbrainz_release_group_id")) if kind == "release" else None
        recording_id = None
        if kind == "recording":
            track = ExternalTrack(provider=ref.provider, id=item["id"], title=item["title"],
                                  artists=[item["artist"]] if item.get("artist") else [], album=item.get("release_title"),
                                  isrc=item.get("isrc"))  # fmt: skip
            recording_id = engine.upsert_recording(db, track).id
        subject = "release_group" if group else ("recording" if recording_id else ("video" if kind == "video"
                                                                                   else "feed_item"))  # fmt: skip
        event_id = changes.record(
            db, change_type="addition" if group or recording_id else "announcement", subject_kind=subject,
            key=changes.dedupe_key("module", ref.provider, ref.external_id, item["id"]), title=item["title"],
            provider=ref.provider, source_kind="module", source_id=ref.external_id, confidence="unconfirmed",
            release_group_id=group.id if group else None, external_recording_id=recording_id,
            artist_id=group.artist_id if group else None,
            details={"item_kind": kind, "artist": item.get("artist"), "release_title": item.get("release_title"),
                     "release_date": item.get("release_date"), "published_at": item.get("published_at"),
                     "musicbrainz_artist_id": item.get("musicbrainz_artist_id"),
                     "module_confidence": item.get("confidence"), "subtitle": item.get("artist")},
        )  # fmt: skip
        if event_id is None:
            continue
        if group is not None:
            ikind, ikey = "search_match", item_key("rg", group.id)
        elif recording_id is not None:
            ikind, ikey = "search_match", item_key("ext", recording_id)
        else:
            ikind, ikey = "announcement", item_key("change", event_id)
        found.append(targets.Match(event_id, ikey, ikind, item["title"], release_group_id=group.id if group else None,
                                   external_recording_id=recording_id, artist_id=group.artist_id if group else None,
                                   confidence=item.get("confidence")))  # fmt: skip
    details["cursor"] = cursor
    details["since"] = clock.now().isoformat()
    ref.details = details
    db.flush()
    delivered = targets.deliver(db, targets_, found, discovery_type="module")
    return sum(len(v) for v in delivered.values())


__all__ = ["check", "prepare", "types", "validate_filters"]
