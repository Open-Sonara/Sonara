"""WS: label targets (§53.2). MusicBrainz browses a label's releases (strict page caps, within the budget); release
groups are stored through WR's store functions (``collections/catalog.py``) so lifecycle, date history and change
events apply; the change events carry ``source_kind`` label and ``source_id`` the label MBID, which is how each target
owner gets their matches (Discovery Inbox kind ``label_release``).

How a check stays small (MusicBrainz asks not to poll for changes): one release search by label id and date
(``laid:<id> AND date:[since TO 9999]``, at most :data:`PAGES` pages of 100), so a big label's back catalog is never
walked; ``since`` is the last complete check minus :data:`OVERLAP_DAYS` (late-indexed releases), and a new target
starts :data:`FIRST_WINDOW_DAYS` back. A release of a group the catalog doesn't know yet costs one lookup of the group
(its first release date and types, so a reissue on the label never redates the original), at most
:data:`LOOKUPS_PER_CHECK` per check; the rest waits for the next pass. A release dated before the window was already
known is recorded as an older release (``is_new_release`` false), never as new.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ServiceUnavailable, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import ExternalCatalogReference, MonitoringTarget, ReleaseEdition, ReleaseGroup, User
from sonara.providers.catalog.base import NotFoundError, ProviderError, Unavailable
from sonara.services.watch import base, changes, clock, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import ReferenceKey, RequestBudget, item_key

PAGE = 100
PAGES = 2  # at most 200 releases a check
LOOKUPS_PER_CHECK = 20  # new release groups looked up a check
FIRST_WINDOW_DAYS = 90
OVERLAP_DAYS = 30
NEW_DAYS = (
    60  # a release dated within this many days (or later) is new; older ones are "newly discovered older"
)
PRIMARY_TYPES = ("album", "single", "ep", "broadcast", "other")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def musicbrainz(*, asked: bool = False) -> Any:
    """The MusicBrainz catalog provider. ``asked`` (a person's request): ServiceUnavailable when it's off; otherwise
    ProviderError, which the pass records on the reference."""
    from sonara.providers.catalog import registry

    provider = registry.get("musicbrainz")
    if provider is None or not provider.available():
        if asked:
            raise ServiceUnavailable("MusicBrainz isn't available on this server.")
        raise ProviderError("MusicBrainz isn't available on this server.")
    return provider


def mbid(value: Any, field_name: str) -> str:
    text = str(value or "").strip().lower()
    if not _UUID.fullmatch(text):
        raise ValidationFailed({field_name: ["a MusicBrainz id"]})
    return text


def clean_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """``{"primary_types": [album|single|ep|broadcast|other], "date_from": "YYYY[-MM[-DD]]"}``, both optional."""
    unknown = sorted(set(filters) - {"primary_types", "date_from"})
    if unknown:
        raise ValidationFailed({f"filters.{k}": ["not a label filter"] for k in unknown})
    out: dict[str, Any] = {}
    types = filters.get("primary_types")
    if types:
        if not isinstance(types, list) or any(t not in PRIMARY_TYPES for t in types):
            raise ValidationFailed({"filters.primary_types": [f"some of {', '.join(PRIMARY_TYPES)}"]})
        out["primary_types"] = sorted(set(types))
    if filters.get("date_from"):
        value = str(filters["date_from"]).strip()
        if not _DATE.fullmatch(value):
            raise ValidationFailed({"filters.date_from": ["a date as YYYY, YYYY-MM or YYYY-MM-DD"]})
        out["date_from"] = value
    return out


def _label_out(found: dict[str, Any]) -> dict[str, Any]:
    return {"musicbrainz_label_id": found["id"], "name": plain_text(found.get("name"), 300),
            "country": found.get("country"), "type": found.get("type"),
            "disambiguation": plain_text(found.get("disambiguation"), 200) or None}  # fmt: skip


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"musicbrainz_label_id"}`` (or ``{"name"}`` resolved to one label); ``filters``: release
    types, date window. Returns the draft with the label's name."""
    clean = clean_filters(filters)
    provider = musicbrainz(asked=True)
    try:
        if subject.get("musicbrainz_label_id"):
            found = provider.get_label(mbid(subject["musicbrainz_label_id"], "subject.musicbrainz_label_id"))
        elif str(subject.get("name") or "").strip():
            name = str(subject["name"]).strip()[:200]
            hits = provider.search_labels(name, limit=5)
            exact = [h for h in hits if h["name"].casefold() == name.casefold()]
            if len(exact) != 1:
                raise ValidationFailed({"subject.name": ["several labels or none have this name: choose one from "
                                                         "the search"]})  # fmt: skip
            found = exact[0]
        else:
            raise ValidationFailed({"subject.musicbrainz_label_id": ["choose a label"]})
    except NotFoundError as exc:
        raise ValidationFailed({"subject.musicbrainz_label_id": ["MusicBrainz has no such label"]}) from exc
    except ProviderError as exc:
        raise ServiceUnavailable("MusicBrainz didn't answer. Try again later.") from exc
    label = _label_out(found)
    name = label["name"] or "Label"
    details = {k: label[k] for k in ("country", "type", "disambiguation") if label[k]}
    return TargetDraft(kind="label", name=name, reference=ReferenceKey("musicbrainz", "label", label["musicbrainz_label_id"]),
                       filters=clean, reference_name=name, reference_details=details)  # fmt: skip


def search(db: Session, q: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Labels matching ``q`` for the create form: ``[{musicbrainz_label_id, name, country, disambiguation}]``."""
    q = (q or "").strip()
    if not q:
        return []
    provider = musicbrainz(asked=True)
    try:
        return [_label_out(h) for h in provider.search_labels(q[:200], limit=max(1, min(limit, 25)))]
    except Unavailable as exc:
        raise ServiceUnavailable("MusicBrainz didn't answer. Try again later.") from exc
    except ProviderError as exc:
        raise ServiceUnavailable(f"MusicBrainz refused the search: {plain_text(exc, 200)}") from exc


def _group_by_mbid(db: Session, group_mbid: str) -> ReleaseGroup | None:
    try:
        value = uuid.UUID(group_mbid)
    except ValueError:
        return None
    return db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_release_group_id == value))


def _mark_label(db: Session, releases: list[Any], name: str | None) -> None:
    """The label on its editions (when the catalog didn't say)."""
    if not name:
        return
    ids = []
    for release in releases:
        try:
            ids.append(uuid.UUID(release.id))
        except ValueError:
            continue
    if not ids:
        return
    for edition in db.scalars(select(ReleaseEdition).where(ReleaseEdition.musicbrainz_release_id.in_(ids),
                                                           ReleaseEdition.label.is_(None))):  # fmt: skip
        edition.label = name[:300]


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Browse the label's releases since the reference's last check and store them; returns new matches."""
    from sonara.services.collections import catalog

    provider = musicbrainz()
    today = clock.today_utc()
    details = dict(ref.details or {})
    start = (today - timedelta(days=FIRST_WINDOW_DAYS)).isoformat()
    through = details.get("checked_through")
    if isinstance(through, str):
        with contextlib.suppress(ValueError):
            start = (date.fromisoformat(through) - timedelta(days=OVERLAP_DAYS)).isoformat()
    releases: list[Any] = []
    truncated = waiting = False
    for page in range(PAGES):
        if not budget.spend("musicbrainz"):
            if page == 0:
                raise targets.Deferred()
            waiting = True
            break
        found, total = provider.label_releases(ref.external_id, since=start, limit=PAGE, offset=page * PAGE)
        releases += found
        if (page + 1) * PAGE >= total or not found:
            break
    else:
        truncated = True  # a label releasing more than PAGES pages in the window: the newest pages only
    groups: dict[str, list[Any]] = {}
    for release in releases:
        if release.release_group_id:
            groups.setdefault(str(release.release_group_id), []).append(release)
    cap = int(base.settings(db).max_discoveries_per_refresh)
    new_after = (today - timedelta(days=NEW_DAYS)).isoformat()
    found_matches: list[targets.Match] = []
    lookups = 0
    for group_mbid, items in groups.items():
        if len(found_matches) >= cap:
            waiting = True
            break
        group = _group_by_mbid(db, group_mbid)
        if group is None:
            if lookups >= LOOKUPS_PER_CHECK or not budget.spend("musicbrainz"):
                waiting = True
                continue
            lookups += 1
            try:
                info = provider.release_group_info(group_mbid)
            except NotFoundError:
                continue
            info.editions = list(items)
            group = catalog.store_release_group(db, "musicbrainz", info)
        else:
            for release in items:
                catalog.store_release(db, "musicbrainz", release, release_group=group)
        _mark_label(db, items, ref.name)
        when = group.first_release_date
        title = plain_text(group.title, 300) or "Untitled"
        event_id = changes.record(
            db, change_type="addition", subject_kind="release_group",
            key=changes.dedupe_key("label", ref.external_id, group.id), title=title, provider="musicbrainz",
            source_kind="label", source_id=ref.external_id, confidence="catalog",
            is_new_release=bool(when and when >= new_after), artist_id=group.artist_id,
            musicbrainz_artist_id=group.musicbrainz_artist_id, release_group_id=group.id,
            details={"label": plain_text(ref.name, 300) or None, "primary_type": group.primary_type, "date": when,
                     "subtitle": plain_text(group.artist_name, 300) or None},
        )  # fmt: skip
        if event_id is not None:
            found_matches.append(targets.Match(event_id, item_key("rg", group.id), "label_release", title,
                                               release_group_id=group.id, artist_id=group.artist_id,
                                               facets={"primary_type": group.primary_type, "date": when}))  # fmt: skip
    if not waiting:
        details["checked_through"] = today.isoformat()
        details["truncated"] = truncated
    ref.details = details
    db.flush()
    delivered = targets.deliver(db, targets_, found_matches, discovery_type="release")
    matched = sum(len(v) for v in delivered.values())
    if waiting:
        raise targets.Deferred(matched)  # the rest on the next pass, from the same window
    return matched


__all__ = ["check", "clean_filters", "musicbrainz", "prepare", "search"]
