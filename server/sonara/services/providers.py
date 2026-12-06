"""Music-service providers in use: availability, health, universal URL import, recording identity, history import
(a wrapper around Sonara Migration since Phase 38).

Sonara keeps working when any provider is down: provider errors become structured messages, never crashes, and
the local library is always the source of truth.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, ListeningEvent, RecordingFingerprint, Track, TrackExternalId, User
from sonara.providers.catalog import http, registry
from sonara.providers.catalog.base import AuthRequired, ExternalCollection, ProviderError, Unsupported
from sonara.providers.catalog.others import Spotify
from sonara.services import matching

logger = logging.getLogger(__name__)

SOURCE_TYPES = {"spotify": "spotify_api", "youtube": "youtube", "deezer": "deezer", "apple_music": "apple_music",
                "musicbrainz": "musicbrainz", "jamendo": "jamendo", "internet_archive": "internet_archive",
                "feeds": "feed", "tidal": "tidal", "soundcloud": "soundcloud"}  # fmt: skip
PROVIDER_OF_SOURCE = {v: k for k, v in SOURCE_TYPES.items()}
PREVIEW_LIMIT = 500


class ProviderProblem(Exception):
    """A provider failure, turned into a structured API error by the router."""

    def __init__(self, code: str, message: str, provider: str | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.provider = code, message, provider


def disabled(db: Session) -> set[str]:
    from sonara.services.settings import IntegrationSettings, get_group

    return set(get_group(db, "integrations", IntegrationSettings).disabled_providers)


def _provider_for(db: Session, provider_id: str, user: User | None = None) -> Any:
    if provider_id in disabled(db):
        raise ProviderProblem("disabled", "An administrator turned this integration off.", provider_id)
    provider = registry.get(provider_id)
    if provider is None:
        raise ProviderProblem("unknown_provider", "Sonara doesn't know this service.", provider_id)
    if provider_id == "spotify":
        return Spotify(user.id if user else None, db)
    if provider_id == "tidal" and user is not None:
        from sonara.services import tidal_account

        return (
            tidal_account.provider_for(db, user) or provider
        )  # a connected account also reads private playlists
    return provider


def _call(provider_id: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except Unsupported as exc:
        raise ProviderProblem("unsupported", str(exc), provider_id) from exc
    except AuthRequired as exc:
        raise ProviderProblem("auth_required", str(exc), provider_id) from exc
    except ProviderError as exc:
        raise ProviderProblem(getattr(exc, "code", "provider_error"), str(exc), provider_id) from exc


# --- status ---------------------------------------------------------------------------------------------------------


def overview(db: Session) -> list[dict[str, Any]]:
    off = disabled(db)
    out = []
    for p in registry.all_providers():
        out.append({"id": p.id, "name": p.name, "description": p.description, "available": p.available(),
                    "enabled": p.id not in off, "capabilities": p.get_capabilities(), "requires": p.requires,
                    "terms": p.terms, "health": http.health(p.id),
                    "reason": None if p.available() else f"Not set up: needs {p.requires}" if p.requires else "Not set up"})  # fmt: skip
    for pid, name, reason in registry.NOT_AVAILABLE:
        out.append({"id": pid, "name": name, "description": "", "available": False, "enabled": False,
                    "capabilities": [], "requires": None, "terms": "", "health": {}, "reason": reason})  # fmt: skip
    return out


_DOWN_KEY = "integrations:down:"


def failing(provider_id: str) -> bool:
    """Whether a provider's most recent request failed (its last error is newer than its last success)."""
    health = http.health(provider_id)
    error, success = health.get("last_error_at"), health.get("last_success_at")
    return bool(error) and (not success or str(error) > str(success))


def usable(db: Session) -> list[str]:
    """Providers that are set up, switched on and whose last request didn't fail."""
    off = disabled(db)
    return sorted(
        p.id for p in registry.all_providers() if p.available() and p.id not in off and not failing(p.id)
    )


def check_availability(db: Session) -> list[str]:
    """Emit ``integration.unavailable`` for providers whose requests started failing (scheduled with the module
    health checks). Each provider is remembered while it fails, so the event fires on the change, not on every
    check; a success clears it. Returns the failing providers."""
    from sonara.services import hooks

    off = disabled(db)
    down: list[str] = []
    client = get_redis()
    for provider in registry.all_providers():
        if provider.id in off or not provider.available():
            continue
        key = _DOWN_KEY + provider.id
        try:
            if not failing(provider.id):
                client.delete(key)
                continue
            down.append(provider.id)
            if not client.set(key, "1", nx=True, ex=30 * 86400):
                continue
        except Exception:
            logger.warning("could not check a provider's availability", exc_info=True)
            continue
        error = http.health(provider.id).get("last_error")
        hooks.emit(db, "integration.unavailable", {"integration": provider.id, "name": provider.name,
                                                   "kind": "provider", "detail": error})  # fmt: skip
    return down


def check(db: Session, provider_id: str) -> dict[str, Any]:
    provider = _provider_for(db, provider_id)
    result = provider.check_health()
    return {**result, "health": http.health(provider_id)}


def search(
    db: Session, user: User, provider_id: str, query: str, kind: str, limit: int
) -> list[dict[str, Any]]:
    provider = _provider_for(db, provider_id, user)
    if kind == "track":
        return [t.to_json() for t in _call(provider_id, provider.search_tracks, query, limit=limit)]
    method = provider.search_albums if kind == "album" else provider.search_artists
    return [{"provider": c.provider, "kind": c.kind, "id": c.id, "name": c.name, "owner": c.owner, "url": c.url,
             "artwork_url": c.artwork_url, "total": c.total} for c in _call(provider_id, method, query, limit=limit)]  # fmt: skip


# --- universal URL import -----------------------------------------------------------------------------------------


def _collection(db: Session, user: User, url: str) -> tuple[Any, ExternalCollection]:
    url = url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValidationFailed({"url": ["paste a link that starts with https://"]})
    ref = registry.detect(url)
    if (ref is None or ref.provider == "feeds") and user.kind == "demo":
        from sonara.services import demo

        demo.refuse(user, "outbound")  # feeds are fetched from any address
    if ref is None and "feeds" not in disabled(db):
        from sonara.providers.catalog import feeds

        ref = feeds.sniff(url)  # any other address may still be an RSS, Atom or podcast feed
    if ref is None:
        raise ProviderProblem("unrecognized", "No integration recognizes this link, and it isn't a feed.")
    provider = _provider_for(db, ref.provider, user)
    collection = _call(ref.provider, provider.fetch, ref)
    return ref, collection


def preview(db: Session, user: User, url: str) -> dict[str, Any]:
    """What a link contains and how its tracks match the library — nothing is changed."""
    from sonara.services.imports.service import thresholds

    ref, collection = _collection(db, user, url)
    limits = thresholds(db)
    items = []
    counts = {"matched": 0, "review": 0, "unmatched": 0}
    for track in collection.tracks[:PREVIEW_LIMIT]:
        known = db.scalar(select(TrackExternalId.track_id).where(TrackExternalId.provider == track.provider,
                                                                 TrackExternalId.external_id == track.id))  # fmt: skip
        if known is not None:
            items.append({"track": track.to_json(), "match": {"status": "matched", "track_id": str(known), "score": 100,
                                                               "identifier": "external_id"}})  # fmt: skip
            counts["matched"] += 1
            continue
        result = matching.match(db, matching.TrackRef(title=track.title, artists=tuple(track.artists), album=track.album,
                                                      duration_ms=track.duration_ms, isrc=track.isrc,
                                                      explicit=track.explicit), limits)  # fmt: skip
        status = {"auto": "matched", "review": "review"}.get(result.decision, "unmatched")
        counts[status] += 1
        best = result.best
        items.append({"track": track.to_json(), "match": {
            "status": status, "track_id": str(best[0]) if best and status != "unmatched" else None,
            "score": best[1].score if best else None, "identifier": None}})  # fmt: skip
    return {"provider": ref.provider, "kind": ref.kind, "id": ref.id, "url": ref.url, "name": collection.name,
            "owner": collection.owner, "artwork_url": collection.artwork_url, "total": len(collection.tracks),
            "shown": len(items), "counts": counts, "items": items,
            "importable": ref.provider in SOURCE_TYPES}  # fmt: skip


def import_url(db: Session, user: User, url: str, name: str | None) -> Any:
    """Create an import from a link; the usual matching, review and apply steps follow."""
    from sonara.services.imports import service as imports
    from sonara.services.imports.parsers import ImportedEntry, ImportedPlaylist

    ref, collection = _collection(db, user, url)
    if ref.provider not in SOURCE_TYPES:
        raise ProviderProblem("unsupported", "Links from this service can't be imported.", ref.provider)
    if not collection.tracks:
        raise Conflict("This link has no tracks to import.")
    entries = [ImportedEntry(title=t.title or "Untitled", artists=t.artists, album=t.album, duration_ms=t.duration_ms,
                             isrc=t.isrc, explicit=t.explicit, source_id=t.id or None, source_url=t.url)
               for t in collection.tracks]  # fmt: skip
    source = registry.get(ref.provider)
    playlist = ImportedPlaylist(name=(name or collection.name or "Imported")[:200],
                                description=f"Imported from {source.name}" if source else "",
                                source_type=SOURCE_TYPES[ref.provider], entries=entries)  # fmt: skip
    return imports.create_batch(db, user, playlist, source_ref=ref.url)


# --- recording identity -------------------------------------------------------------------------------------------


def link(db: Session, track_id: uuid.UUID, provider: str, external_id: str | None, *, url: str | None = None,
         source: str = "import") -> None:  # fmt: skip
    """Remember that ``external_id`` at ``provider`` is this local recording (first link wins)."""
    if not external_id:
        return
    db.execute(insert(TrackExternalId).values(track_id=track_id, provider=provider[:24], external_id=external_id[:200],
                                              url=url, source=source).on_conflict_do_nothing())  # fmt: skip


def identifiers(db: Session, track_id: uuid.UUID) -> dict[str, Any]:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    links = [{"provider": r.provider, "id": r.external_id, "url": r.url, "source": r.source}
             for r in db.scalars(select(TrackExternalId).where(TrackExternalId.track_id == track_id)
                                 .order_by(TrackExternalId.provider))]  # fmt: skip
    for key in db.scalars(
        select(AudioFile.source_key).where(AudioFile.track_id == track_id, AudioFile.source_key.is_not(None))
    ):
        provider, _, rest = str(key).partition(":")
        ident = rest.split(":", 1)[-1]
        if not any(entry["provider"] == provider and entry["id"] == ident for entry in links):
            links.append({"provider": provider, "id": ident, "url": None, "source": "acquisition"})
    fingerprints = db.scalar(
        select(RecordingFingerprint.id).where(RecordingFingerprint.track_id == track_id).limit(1)
    )
    return {"track_id": str(track_id), "isrc": track.isrc,
            "musicbrainz_recording_id": str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
            "fingerprinted": fingerprints is not None, "external_ids": links}  # fmt: skip


def link_import_matches(db: Session, batch: Any) -> int:
    """After an import is applied, remember the service ids of its matched entries."""
    from sonara.models import ImportEntry

    provider = PROVIDER_OF_SOURCE.get(batch.source_type)
    if provider is None:
        return 0
    owner = db.get(User, batch.owner_id)
    if owner is not None and owner.kind == "demo":
        return 0  # demo guests' matches aren't remembered library-wide
    count = 0
    for entry in db.scalars(select(ImportEntry).where(ImportEntry.batch_id == batch.id, ImportEntry.status == "matched",
                                                      ImportEntry.source_id.is_not(None), ImportEntry.track_id.is_not(None))):  # fmt: skip
        if entry.track_id is not None:
            link(db, entry.track_id, provider, entry.source_id, url=entry.source_url, source="import")
            count += 1
    return count


# --- listening history import -------------------------------------------------------------------------------------
#
# ``POST /me/history/import`` is a thin wrapper around Sonara Migration (Phase 38, decisions §10): it finds or makes
# the person's ListenBrainz source and a plan importing its listening history, creates a job and runs it on their
# behalf (the request is their approval). The importer behind it keeps every listen (unmatched ones with their names),
# never fabricates durations, has no cap, checkpoints durably and dedupes against plays from other sources; a later
# request imports only newer listens (a sync from the stored checkpoint).

HISTORY_WRAPPER = "history_import"  # migration_jobs.params.requested_via of the jobs this endpoint creates
_WRAPPER_STATES = {"queued": "queued", "ready": "queued", "running": "running", "waiting": "running",
                   "pausing": "running", "paused": "paused", "cancelling": "running", "completed": "completed",
                   "completed_with_errors": "completed", "failed": "failed", "cancelled": "failed",
                   "rolling_back": "running", "rolled_back": "failed"}  # fmt: skip


def _history_source(db: Session, user: User, username: str) -> Any:
    from sonara.models import MigrationSource
    from sonara.services.migrate import sources

    found = db.scalar(select(MigrationSource).where(
        MigrationSource.owner_id == user.id, MigrationSource.adapter == "listenbrainz",
        MigrationSource.account_ref == username, MigrationSource.state != "disconnected",
    ).order_by(MigrationSource.created_at).limit(1))  # fmt: skip
    if found is not None:
        return found
    return sources.create(
        db, user, adapter="listenbrainz", name=f"ListenBrainz ({username})", account_ref=username
    )


def _history_plan(db: Session, user: User, source: Any) -> Any:
    from sonara.models import MigrationPlan
    from sonara.services.migrate import plans

    for plan in db.scalars(select(MigrationPlan).where(MigrationPlan.source_id == source.id,
                                                       MigrationPlan.owner_id == user.id,
                                                       MigrationPlan.state != "archived")
                           .order_by(MigrationPlan.created_at)):  # fmt: skip
        if plans.enabled_categories(plan) == ["history"]:
            return plan
    return plans.create(db, user, source_id=source.id, name="Listening history from ListenBrainz",
                        categories={"history": {"enabled": True, "options": {}}})  # fmt: skip


def _wrapper_jobs(db: Session, user_id: uuid.UUID) -> Any:
    from sonara.models import MigrationJob

    return (select(MigrationJob).where(MigrationJob.owner_id == user_id,
                                       MigrationJob.params["requested_via"].astext == HISTORY_WRAPPER)
            .order_by(MigrationJob.created_at.desc()))  # fmt: skip


def start_history_import(db: Session, user: User, provider_id: str, username: str) -> dict[str, Any]:
    """Start importing someone's public ListenBrainz listens (a personal migration job). An import already under way
    for them is returned as it is instead of starting another."""
    from sonara.models import MigrationCheckpoint, MigrationJob
    from sonara.models.migrate import JOB_ACTIVE
    from sonara.services.migrate import engine
    from sonara.worker import dispatch

    if provider_id != "listenbrainz":
        raise ProviderProblem(
            "unsupported", "Listening history can be imported from ListenBrainz.", provider_id
        )
    _provider_for(db, provider_id, user)
    if not user.history_enabled:
        raise Conflict("Turn on listening history in your privacy settings first.")
    username = username.strip()
    if not username:
        raise ValidationFailed({"username": ["enter a ListenBrainz user name"]})
    active = db.scalar(_wrapper_jobs(db, user.id).where(MigrationJob.state.in_(JOB_ACTIVE)).limit(1))
    if active is not None:
        return _wrapper_status(db, active)
    source = _history_source(db, user, username)
    plan = _history_plan(db, user, source)
    synced = db.scalar(select(MigrationCheckpoint.id).where(MigrationCheckpoint.source_id == source.id,
                                                           MigrationCheckpoint.category == "history").limit(1))  # fmt: skip
    job = engine.create_job(db, plan, user, kind="sync" if synced is not None else "import", preview=False,
                            params={"requested_via": HISTORY_WRAPPER})  # fmt: skip
    dispatch.enqueue_after_commit(db, "history.import", queue="default", user_id=str(user.id), provider=provider_id,
                                  username=username, job_id=str(job.id))  # fmt: skip
    return _wrapper_status(db, job)


def run_history_import(user_id: uuid.UUID, provider_id: str, username: str, *,
                       job_id: uuid.UUID | None = None) -> dict[str, Any] | None:  # fmt: skip
    """The worker side of :func:`start_history_import`: make the job's preview, approve it for the person who asked
    and queue the import (the migration worker runs it). Returns the status."""
    from sonara.db.session import session_scope
    from sonara.models import MigrationJob
    from sonara.services.migrate import engine

    del provider_id, username
    with session_scope() as db:
        job = db.get(MigrationJob, job_id) if job_id is not None else db.scalar(
            _wrapper_jobs(db, user_id).where(MigrationJob.state == "queued").limit(1))  # fmt: skip
        if job is None or job.owner_id != user_id:
            return history_status(db, user_id)
        target = job.id
    outcome = engine.run(target, worker_id="history-import")
    with session_scope() as db:
        job = db.get(MigrationJob, target)
        user = db.get(User, user_id)
        if outcome == "ready" and job is not None and user is not None and job.state == "ready":
            try:
                engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
            except SonaraError as exc:
                # refused (the source went away, an approval check): say why, don't wait
                db.rollback()
                job = db.get(MigrationJob, target)
                if job is not None and job.state == "ready":
                    job.state, job.finished_at, job.error = "cancelled", utcnow(), exc.message
                    db.flush()
        return history_status(db, user_id)


def _wrapper_status(db: Session, job: Any) -> dict[str, Any]:
    from sonara.models import MigrationSource

    counters = job.counters or {}
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    unmatched = int(db.scalar(select(func.count()).select_from(ListeningEvent).where(
        ListeningEvent.migration_job_id == job.id, ListeningEvent.track_id.is_(None))) or 0)  # fmt: skip
    error = job.error
    if error is None and job.state in ("completed_with_errors", "failed"):
        from sonara.models import MigrationJobStage

        error = db.scalar(select(MigrationJobStage.error).where(MigrationJobStage.job_id == job.id,
                                                                MigrationJobStage.error.isnot(None)).limit(1))  # fmt: skip
    return {
        "state": _WRAPPER_STATES.get(job.state, job.state),
        "provider": "listenbrainz",
        "username": source.account_ref if source is not None else None,
        "fetched": int(counters.get("discovered", 0)),
        "added": int(counters.get("imported", 0)),
        "already_known": int(counters.get("skipped", 0)) + int(counters.get("merged", 0)),
        "merged": int(counters.get("merged", 0)),
        "unmatched": unmatched,
        "error": error,
        "job_id": str(job.id),
        "source_id": str(job.source_id) if job.source_id else None,
        "started_at": job.started_at.isoformat() if job.started_at else job.created_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def history_status(db: Session, user_id: uuid.UUID) -> dict[str, Any] | None:
    """The person's latest history import through this endpoint (None when there is none)."""
    job = db.scalar(_wrapper_jobs(db, user_id).limit(1))
    return _wrapper_status(db, job) if job is not None else None
