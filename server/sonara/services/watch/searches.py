"""WS: discovery searches (§53.23). Structured filters only (:data:`FILTERS`: genre/tag, type, label, date window,
country, version type; ``composer`` is refused, below), MusicBrainz search by default, Deezer optional; at least
``watch.search_min_interval_hours`` between runs, at most ``watch.search_results_per_run`` new results per run, the
person's cap; no unrestricted crawling. Matches → ``watch.discovery_matched`` (user scope) and the Discovery Inbox
(kind ``search_match``).

A run is one request: one page (:data:`PAGE`) of MusicBrainz's documented search, never further pages.

* Releases (no version type): the release-group search (``tag``, ``primarytype``, ``secondarytype``,
  ``firstreleasedate``), or the release search when a label or country is asked for (both are release facts), folded
  into release groups. Results are stored in the shared catalog (WR's store functions) so they can be monitored.
* Versions (``version_type``): the recording search for titles that say so (``tag``, dates, country, types), each
  result checked like version detection reads titles.
* Deezer: a label's albums (``label:"…"``) or tracks of a version type; other filters are MusicBrainz's only.
* ``composer``: refused with an explanation (MusicBrainz's searches can't filter releases or recordings by composer;
  a composition target watches one song's versions instead).

What a search has returned is remembered on its reference (``details.seen``, at most :data:`MAX_SEEN` ids): the
first run takes what's there as known and only offers what's dated within :data:`NEW_DAYS`; later runs offer what
wasn't there before, at most ``search_results_per_run``; the rest waits for the next run.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.text import plain_text
from sonara.models import ExternalCatalogReference, MonitoringTarget, ReleaseGroup, User
from sonara.providers.catalog.base import ExternalCollection, ExternalTrack, ProviderError
from sonara.services.watch import base, changes, clock, compositions, labels, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import ReferenceKey, RequestBudget, item_key

FILTERS = ("genre", "tag", "primary_type", "secondary_type", "label", "date_from", "date_to", "country", "composer",
           "version_type", "provider")  # fmt: skip
PROVIDERS = ("musicbrainz", "deezer")
PRIMARY_TYPES = ("album", "single", "ep", "broadcast", "other")
SECONDARY_TYPES = ("compilation", "soundtrack", "spokenword", "interview", "audiobook", "audio drama", "live", "remix",
                   "dj-mix", "mixtape/street", "demo", "field recording")  # fmt: skip
NARROWING = ("genre", "tag", "label", "version_type")  # at least one: no unrestricted crawling
DEEZER_FILTERS = ("label", "version_type", "provider")
PAGE = 100
MAX_SEEN = 1000
NEW_DAYS = 60
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def validate_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Normalized filters (ValidationFailed per field); at least one narrowing filter is required."""
    errors: dict[str, list[str]] = {}
    for key in sorted(set(filters) - set(FILTERS)):
        errors[f"filters.{key}"] = ["not a discovery search filter"]
    out: dict[str, Any] = {}
    provider = filters.get("provider") or "musicbrainz"
    if provider not in PROVIDERS:
        errors["filters.provider"] = ["musicbrainz or deezer"]
    out["provider"] = provider
    for key in ("genre", "tag"):
        value = filters.get(key)
        if value in (None, ""):
            continue
        text = plain_text(value, 100).casefold() if isinstance(value, str) else ""
        if not text:
            errors[f"filters.{key}"] = ["a word or two (at most 100 characters)"]
        else:
            out[key] = text
    for key, allowed in (("primary_type", PRIMARY_TYPES), ("secondary_type", SECONDARY_TYPES)):
        if filters.get(key) not in (None, ""):
            if filters[key] not in allowed:
                errors[f"filters.{key}"] = [f"one of {', '.join(allowed)}"]
            else:
                out[key] = filters[key]
    if filters.get("label") not in (None, ""):
        value = str(filters["label"]).strip()
        if _UUID.fullmatch(value.lower()):
            out["label"] = value.lower()
        elif value and len(value) <= 200:
            out["label"] = plain_text(value, 200)
        else:
            errors["filters.label"] = ["a label name or MusicBrainz label id"]
    for key in ("date_from", "date_to"):
        if filters.get(key) not in (None, ""):
            value = str(filters[key]).strip()
            if not _DATE.fullmatch(value):
                errors[f"filters.{key}"] = ["a date as YYYY, YYYY-MM or YYYY-MM-DD"]
            else:
                out[key] = value
    if "date_from" in out and "date_to" in out and out["date_from"] > out["date_to"]:
        errors["filters.date_to"] = ["on or after the start"]
    if filters.get("country") not in (None, ""):
        value = str(filters["country"]).strip().upper()
        if not _COUNTRY.fullmatch(value):
            errors["filters.country"] = ["a two-letter country code (ISO 3166)"]
        else:
            out["country"] = value
    if filters.get("composer") not in (None, ""):
        errors["filters.composer"] = ["MusicBrainz's search can't filter by composer. Monitor one of their "
                                      "compositions for new versions instead."]  # fmt: skip
    if filters.get("version_type") not in (None, ""):
        if filters["version_type"] not in compositions.VERSION_TYPES:
            errors["filters.version_type"] = [f"one of {', '.join(compositions.VERSION_TYPES)}"]
        else:
            out["version_type"] = filters["version_type"]
    if "version_type" in out and "label" in out:
        errors["filters.label"] = [
            "a label can't be combined with a version type (recordings carry no label)"
        ]
    if provider == "deezer":
        for key in sorted(set(out) - set(DEEZER_FILTERS)):
            errors[f"filters.{key}"] = ["only on MusicBrainz"]
        if not ("label" in out or "version_type" in out):
            errors["filters.label"] = ["Deezer searches need a label or a version type"]
    if not any(k in out for k in NARROWING) and not errors:
        errors["filters"] = ["give a genre, tag, label or version type (a search without one would crawl the "
                             "whole catalog)"]  # fmt: skip
    if errors:
        raise ValidationFailed(errors)
    return dict(sorted(out.items()))


def reference_id(filters: dict[str, Any]) -> str:
    """The shared reference's id: the SHA-256 of the canonical filters (the same search by two people is one)."""
    canonical = json.dumps(filters, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def describe(filters: dict[str, Any]) -> str:
    """A plain name for a search ("Tag synthwave · albums · 2026 · label Monstercat")."""
    parts = []
    if filters.get("genre"):
        parts.append(f"genre {filters['genre']}")
    if filters.get("tag"):
        parts.append(f"tag {filters['tag']}")
    if filters.get("version_type"):
        parts.append(f"{filters['version_type'].replace('_', ' ')} versions")
    if filters.get("primary_type"):
        parts.append(f"{filters['primary_type']}s")
    if filters.get("secondary_type"):
        parts.append(filters["secondary_type"])
    if filters.get("label"):
        parts.append(f"label {filters['label']}")
    if filters.get("country"):
        parts.append(filters["country"])
    if filters.get("date_from") or filters.get("date_to"):
        parts.append(f"{filters.get('date_from') or '…'} to {filters.get('date_to') or '…'}")
    if filters.get("provider") == "deezer":
        parts.append("on Deezer")
    text = " · ".join(parts)
    return plain_text(text[:1].upper() + text[1:], 300) or "Discovery search"


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject`` is empty (``{}``); the reference id is the SHA-256 of the canonical filters, so the same search
    by two people is one reference."""
    if subject:
        raise ValidationFailed({"subject": ["a discovery search has no subject: use filters"]})
    clean = validate_filters(filters)
    name = describe(clean)
    return TargetDraft(kind="search", name=name, reference=ReferenceKey(clean["provider"], "search", reference_id(clean)),
                       filters=clean, reference_name=name, reference_details={"filters": clean})  # fmt: skip


# --- queries ------------------------------------------------------------------------------------------------------


def _range(field_name: str, start: str | None, end: str | None) -> str | None:
    if not start and not end:
        return None
    return f"{field_name}:[{start or '0000'} TO {end or '9999'}]"


def musicbrainz_query(filters: dict[str, Any]) -> tuple[str, str]:
    """(search entity, Lucene query) of a MusicBrainz discovery search."""
    from sonara.providers.metadata import musicbrainz as mb

    terms: list[str] = []
    for key in ("genre", "tag"):
        if filters.get(key):
            terms.append(f"tag:{mb.lucene(filters[key])}")
    if filters.get("primary_type"):
        terms.append(f"primarytype:{mb.lucene(filters['primary_type'])}")
    if filters.get("secondary_type"):
        terms.append(f"secondarytype:{mb.lucene(filters['secondary_type'])}")
    if filters.get("version_type"):
        _, word = compositions.SEARCH[filters["version_type"]]
        terms.append(f"recording:{mb.lucene(word)}")
        if filters.get("country"):
            terms.append(f"country:{filters['country']}")
        if (when := _range("firstreleasedate", filters.get("date_from"), filters.get("date_to"))) is not None:
            terms.append(when)
        return "recording", " AND ".join(terms)
    if filters.get("label") or filters.get("country"):
        if filters.get("label"):
            label = filters["label"]
            terms.append(f"laid:{label}" if _UUID.fullmatch(label) else f"label:{mb.lucene(label)}")
        if filters.get("country"):
            terms.append(f"country:{filters['country']}")
        if (when := _range("date", filters.get("date_from"), filters.get("date_to"))) is not None:
            terms.append(when)
        return "release", " AND ".join(terms)
    if (when := _range("firstreleasedate", filters.get("date_from"), filters.get("date_to"))) is not None:
        terms.append(when)
    return "release-group", " AND ".join(terms)


@dataclass(slots=True)
class _Result:
    """One search result before it's stored: its key among the search's results, what to show, and what to store."""

    key: str  # rg:<MusicBrainz release group>, album:deezer:<id>, rec:<provider>:<id>
    title: str
    date: str | None
    subtitle: str | None
    group: ExternalCollection | None = None
    track: ExternalTrack | None = None


def _group_by_mbid(db: Session, mbid: str) -> ReleaseGroup | None:
    try:
        value = uuid.UUID(mbid)
    except ValueError:
        return None
    return db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_release_group_id == value))


def _is_version(track: ExternalTrack, version_type: str) -> bool:
    from sonara.services.external_discovery import reverse

    slug, word = compositions.SEARCH[version_type]
    return reverse.has_type(track.title, slug, word)


def _fetch(filters: dict[str, Any], budget: RequestBudget) -> list[_Result]:
    """One page of the search (one request)."""
    provider_id = filters["provider"]
    if provider_id == "deezer":
        return _deezer(filters, budget)
    provider = labels.musicbrainz()
    if not budget.spend("musicbrainz"):
        raise targets.Deferred()
    entity, query = musicbrainz_query(filters)
    if entity == "release-group":
        groups, _ = provider.search_release_groups(query, limit=PAGE)
        return [_Result(f"rg:{g.id}", plain_text(g.name, 300), g.release_date, plain_text(g.owner, 300) or None,
                        group=g) for g in groups]  # fmt: skip
    if entity == "release":
        editions, _ = provider.search_editions(query, limit=PAGE)
        folded: dict[str, _Result] = {}
        for e in editions:
            if not e.release_group_id:
                continue
            found = folded.get(e.release_group_id)
            if found is None:
                group = ExternalCollection("musicbrainz", "release_group", e.release_group_id, e.name, owner=e.owner,
                                           release_type=e.release_type, secondary_types=list(e.secondary_types))  # fmt: skip
                found = folded[e.release_group_id] = _Result(f"rg:{e.release_group_id}", plain_text(e.name, 300),
                                                             e.release_date, plain_text(e.owner, 300) or None,
                                                             group=group)  # fmt: skip
            assert found.group is not None
            found.group.editions.append(e)
            if e.release_date and (found.date is None or e.release_date < found.date):
                found.date = e.release_date
        return list(folded.values())
    tracks, _ = provider.search_recordings_query(query, limit=PAGE)
    return [_Result(f"rec:musicbrainz:{t.id}", plain_text(t.title, 300), None, plain_text(", ".join(t.artists), 300)
                    or None, track=t) for t in tracks if _is_version(t, filters["version_type"])]  # fmt: skip


def _deezer(filters: dict[str, Any], budget: RequestBudget) -> list[_Result]:
    from sonara.providers.catalog import registry
    from sonara.providers.metadata import musicbrainz as mb

    provider = registry.get("deezer")
    if provider is None or not provider.available():
        raise ProviderError("Deezer isn't available on this server.")
    if not budget.spend("deezer"):
        raise targets.Deferred()
    if filters.get("version_type"):
        _, word = compositions.SEARCH[filters["version_type"]]
        tracks = provider.search_tracks(word, limit=PAGE)
        return [_Result(f"rec:deezer:{t.id}", plain_text(t.title, 300), None, plain_text(", ".join(t.artists), 300)
                        or None, track=t) for t in tracks if _is_version(t, filters["version_type"])]  # fmt: skip
    albums = provider.search_albums(f"label:{mb.lucene(filters['label'])}", limit=PAGE)
    return [_Result(f"album:deezer:{a.id}", plain_text(a.name, 300), a.release_date, plain_text(a.owner, 300) or None,
                    group=a) for a in albums]  # fmt: skip


def _store(db: Session, provider: str, result: _Result) -> tuple[uuid.UUID | None, uuid.UUID | None, Any]:
    """(release group id, external recording id, the group) of a result, stored in the shared catalog."""
    from sonara.services.collections import catalog
    from sonara.services.external_discovery import engine

    if result.track is not None:
        return None, engine.upsert_recording(db, result.track).id, None
    assert result.group is not None
    group = _group_by_mbid(db, result.group.id) if result.group.kind == "release_group" else None
    if group is None:
        group = catalog.store_release_group(db, provider, result.group)
    else:
        for edition in result.group.editions:
            catalog.store_release(db, provider, edition, release_group=group)
    return group.id, None, group


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Run the search once (within the interval and budget); record new results; returns new matches."""
    cfg = base.settings(db)
    now = clock.now()
    interval = timedelta(hours=int(cfg.search_min_interval_hours))
    if ref.checked_at is not None and now - ref.checked_at < interval - timedelta(minutes=5):
        ref.next_refresh_at = ref.checked_at + interval
        raise targets.Deferred()  # at most one run per interval, however it was asked for
    stored = (ref.details or {}).get("filters") or (targets_[0].filters if targets_ else {})
    filters = validate_filters(dict(stored))
    results = _fetch(filters, budget)
    details = dict(ref.details or {})
    seen = [s for s in details.get("seen") or [] if isinstance(s, str)]
    known = set(seen)
    fresh = [r for r in results if r.key not in known]
    per_run = int(cfg.search_results_per_run)
    new_after = (clock.today_utc() - timedelta(days=NEW_DAYS)).isoformat()
    if ref.checked_at is None and not seen:
        recent = [r for r in fresh if r.date and r.date >= new_after]
        offer = recent[:per_run]  # the first run: what's there is known, only recent results are offered
        mark = [r for r in fresh if r not in recent] + offer  # recent ones past the cap come next run
    else:
        offer = mark = fresh[:per_run]  # the rest waits for the next run
    found: list[targets.Match] = []
    for result in offer:
        group_id, recording_id, group = _store(db, ref.provider, result)
        version = filters.get("version_type")
        event_id = changes.record(
            db, change_type="version" if recording_id else "addition",
            subject_kind="recording" if recording_id else "release_group",
            key=changes.dedupe_key("search", ref.provider, ref.external_id, result.key), title=result.title,
            provider=ref.provider, source_kind="search", source_id=ref.external_id, confidence="catalog",
            is_new_release=bool(result.date and result.date >= new_after),
            artist_id=group.artist_id if group is not None else None,
            musicbrainz_artist_id=group.musicbrainz_artist_id if group is not None else None,
            release_group_id=group_id, external_recording_id=recording_id,
            details={"subtitle": result.subtitle, "date": result.date, "version_type": version,
                     "primary_type": group.primary_type if group is not None else None},
        )  # fmt: skip
        if event_id is None:
            continue
        key = item_key("rg", group_id) if group_id else item_key("ext", recording_id)
        found.append(targets.Match(event_id, key, "search_match", result.title, release_group_id=group_id,
                                   external_recording_id=recording_id,
                                   artist_id=group.artist_id if group is not None else None,
                                   explicit=result.track.explicit if result.track is not None else None))  # fmt: skip
    details["seen"] = [*seen, *(r.key for r in mark)][-MAX_SEEN:]
    details["filters"] = filters
    details["last_results"] = len(results)
    ref.details = details
    db.flush()
    delivered = targets.deliver(db, targets_, found, discovery_type="search")
    return sum(len(v) for v in delivered.values())


__all__ = ["FILTERS", "check", "describe", "musicbrainz_query", "prepare", "reference_id", "validate_filters"]
