"""Find sources for a wanted recording among the acquisition providers, and say which ones may be used.

Searched: YouTube (through the acquisition provider), and Jamendo (with a client ID), SoundCloud (with app
credentials) and the Internet Archive once an administrator authorized something there. Every hit is scored with the matching engine against
the wanted title, artists, album and duration. A hit counts as **authorized** only when acquiring it would be allowed:
an administrator's grant covers it (the provider, its channel or creator, or the item itself; see
``acquisition.authorization``) *and* the service's own rule allows downloading it (a Jamendo artist allowing
downloads, an archive item with an open license, a SoundCloud track its artist made downloadable). Unauthorized hits
are kept as alternatives an administrator could authorize; they are never acquired.

Every hit carries ``claims`` (Phase 36): what the service says about the file it would deliver, normalized by
:func:`sonara.services.quality.claims.normalize` (codec, bitrate, sample rate … as *claimed*; catalog availability is
never a quality claim). YouTube's search results say nothing about formats, so their claims hold only the provider
until Sonara Quality describes the top ones within its own search budget.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from sonara.providers.acquisition.base import AcquisitionError, InvalidSource, SourceRef
from sonara.providers.catalog.base import ProviderError
from sonara.services import matching

logger = logging.getLogger(__name__)
MIN_SCORE = 50  # alternatives below this are not the same song
AVAILABLE_SCORE = 80  # an authorized source at least this close makes the entry "source available"
MAX_CANDIDATES = 8


def _grants(db: Session, provider: str) -> list[Any]:
    from sonara.services import acquisition

    return acquisition._grants(db, provider)


def _authorized(db: Session, ref: SourceRef, channel_id: str | None, any_source: bool = False) -> bool:
    from sonara.services import acquisition

    return any_source or acquisition.authorization(db, ref, channel_id=channel_id) is not None


def _claims(provider: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    from sonara.services.quality.claims import normalize

    return normalize(raw or {}, provider=provider)


def _entry(ref: SourceRef, provider: str, name: str, *, title: str, artist: str | None, channel: str | None,
           duration_s: int | None, score: int, authorized: bool, note: str | None,
           claims: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    return {"url": ref.canonical_url, "provider": provider, "provider_name": name, "title": title[:300],
            "artist": (artist or None) and artist[:300], "channel": (channel or None) and channel[:300],
            "duration_s": duration_s, "score": score, "authorized": authorized, "note": note,
            "claims": claims if claims is not None else _claims(provider, None)}  # fmt: skip


def _youtube(
    db: Session, wanted: matching.TrackRef, query: str, any_source: bool = False
) -> list[dict[str, Any]]:
    from sonara.providers.acquisition import registry
    from sonara.services.imports.find import SEARCH_LIMIT, _candidate

    out = []
    for media in registry.get("youtube").search(query, limit=SEARCH_LIMIT):
        if media.is_live or media.availability in (
            "private",
            "needs_auth",
            "subscriber_only",
            "premium_only",
        ):
            continue
        candidate = _candidate(media)
        score = matching.score(wanted, candidate).score
        ok = _authorized(db, media.ref, media.channel_id, any_source)
        out.append(_entry(media.ref, "youtube", "YouTube", title=candidate.title,
                          artist=candidate.artists[0] if candidate.artists else None, channel=media.uploader,
                          duration_s=media.duration_s, score=score, authorized=ok,
                          note=None if ok else "Not authorized for acquisition."))  # fmt: skip
    return out


def _jamendo(db: Session, wanted: matching.TrackRef, query: str) -> list[dict[str, Any]]:
    from sonara.providers.acquisition import registry
    from sonara.providers.catalog import jamendo

    provider = registry.get("jamendo")
    out = []
    for item in jamendo.Jamendo().get("/tracks/", {"search": query, "limit": 5}):
        track = jamendo.track_of(item)
        try:
            ref = provider.parse(track.url or "")
        except InvalidSource:
            continue
        score = matching.score(wanted, matching.Candidate(title=track.title, artists=track.artists, album=track.album,
                                                          duration_ms=track.duration_ms)).score  # fmt: skip
        allowed = bool(item.get("audiodownload_allowed"))
        granted = _authorized(db, ref, str(item.get("artist_id") or "") or None)
        out.append(_entry(ref, "jamendo", "Jamendo", title=track.title, artist=track.artists[0] if track.artists else None,
                          channel=item.get("artist_name"), duration_s=track.duration_ms // 1000 if track.duration_ms else None,
                          score=score, authorized=allowed and granted,
                          note=None if allowed and granted else ("The artist doesn't allow downloads." if not allowed
                                                                 else "Not authorized for acquisition."),
                          claims=_claims("jamendo", item)))  # fmt: skip
    return out


def _soundcloud(db: Session, wanted: matching.TrackRef, query: str) -> list[dict[str, Any]]:
    from sonara.providers.catalog import soundcloud

    out = []
    client = soundcloud.SoundCloud()
    for item in client._page("/tracks", {"q": query, "access": "playable,preview"}, 5):
        track = soundcloud.track_of(item)
        if not track.id.isdigit():
            continue
        ref = SourceRef("soundcloud", "track", track.id, f"https://api.soundcloud.com/tracks/{track.id}")
        user: dict[str, Any] = item["user"] if isinstance(item.get("user"), dict) else {}
        channel_id = soundcloud.urn_id(user.get("urn")) or (str(user.get("id")) if user.get("id") else None)
        score = matching.score(wanted, matching.Candidate(title=track.title, artists=track.artists, album=track.album,
                                                          duration_ms=track.duration_ms)).score  # fmt: skip
        allowed = bool(item.get("downloadable")) and str(item.get("download_url") or "").startswith(
            "https://"
        )
        granted = _authorized(db, ref, channel_id)
        out.append(_entry(ref, "soundcloud", "SoundCloud", title=track.title, artist=track.artists[0] if track.artists else None,
                          channel=user.get("username"), duration_s=track.duration_ms // 1000 if track.duration_ms else None,
                          score=score, authorized=allowed and granted,
                          note=None if allowed and granted else ("The artist hasn't made it downloadable." if not allowed
                                                                 else "Not authorized for acquisition."),
                          claims=_claims("soundcloud", item)))  # fmt: skip
    return out


def _archive(db: Session, wanted: matching.TrackRef, query: str) -> list[dict[str, Any]]:
    from sonara.providers.acquisition import registry
    from sonara.providers.catalog import archive

    provider = registry.get("internet_archive")
    out = []
    for collection in archive.InternetArchive().search_albums(query, limit=2):
        data = archive.item(collection.id)
        meta = data.get("metadata") or {}
        open_license = (
            archive.open_license(meta) is not None
            and str(meta.get("access-restricted-item", "")).lower() != "true"
        )
        for f in archive.audio_files(data):
            track = archive.track_of(collection.id, data, f)
            score = matching.score(wanted, matching.Candidate(title=track.title, artists=track.artists, album=track.album,
                                                              duration_ms=track.duration_ms)).score  # fmt: skip
            if score < MIN_SCORE:
                continue
            try:
                ref = provider.parse(track.url or "")
            except InvalidSource:
                continue
            granted = _authorized(db, ref, collection.id)
            out.append(_entry(ref, "internet_archive", "Internet Archive", title=track.title,
                              artist=track.artists[0] if track.artists else None, channel=collection.name,
                              duration_s=track.duration_ms // 1000 if track.duration_ms else None, score=score,
                              authorized=open_license and granted,
                              note=None if open_license and granted else ("No open license: listen-only." if not open_license
                                                                          else "Not authorized for acquisition."),
                              claims=_claims("internet_archive", f)))  # fmt: skip
    return out


def searchable(db: Session) -> list[str]:
    """The acquisition providers to search: YouTube (its hits show what an administrator could authorize), and
    Jamendo, SoundCloud and the Internet Archive once an administrator authorized something there."""
    from sonara.providers.catalog import jamendo, soundcloud
    from sonara.services.providers import disabled

    off = disabled(db)
    out = []
    if "youtube" not in off:
        out.append("youtube")
    if "jamendo" not in off and jamendo.client_id() is not None and _grants(db, "jamendo"):
        out.append("jamendo")
    if "soundcloud" not in off and soundcloud.credentials() is not None and _grants(db, "soundcloud"):
        out.append("soundcloud")
    if "internet_archive" not in off and _grants(db, "internet_archive"):
        out.append("internet_archive")
    return out


def rate_limited(exc: BaseException) -> bool:
    """Whether a search failure is the service asking Sonara to slow down (HTTP 429), not an outage."""
    text = str(exc).lower()
    return "429" in text or "too many requests" in text or "rate limit" in text


def find(db: Session, *, title: str, artists: list[str], album: str | None, duration_ms: int | None,
         any_source: bool = False, providers: list[str] | None = None,
         report: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:  # fmt: skip
    """Scored sources, authorized ones first, and the problems met on the way (a service down, …). With
    ``any_source`` (an administrator's own search) YouTube hits count as authorized; the other services keep their
    own download rules. ``providers`` limits the search to those of :func:`searchable` (Sonara Quality leaves out the
    ones that asked it to slow down); ``report`` receives each searched provider's outcome: ``ok``, ``rate_limited``
    (HTTP 429) or ``error``."""
    wanted = matching.TrackRef(title=title, artists=tuple(artists), album=album, duration_ms=duration_ms)
    query = f"{artists[0] if artists else ''} {title}".strip()
    found: list[dict[str, Any]] = []
    problems: list[str] = []
    searchers = {
        "youtube": _youtube,
        "jamendo": _jamendo,
        "soundcloud": _soundcloud,
        "internet_archive": _archive,
    }
    for provider in searchable(db):
        if providers is not None and provider not in providers:
            continue
        try:
            found += (
                _youtube(db, wanted, query, any_source)
                if provider == "youtube"
                else searchers[provider](db, wanted, query)
            )
        except (AcquisitionError, ProviderError, InvalidSource, OSError) as exc:
            logger.info("source search failed", extra={"provider": provider, "reason": str(exc)})
            problems.append(f"{provider}: {exc}"[:200])
            if report is not None:
                report[provider] = "rate_limited" if rate_limited(exc) else "error"
            continue
        if report is not None:
            report[provider] = "ok"
    found = [c for c in found if int(c["score"]) >= MIN_SCORE]
    found.sort(key=lambda c: (not c["authorized"], -int(c["score"])))
    unique: dict[str, dict[str, Any]] = {}
    for c in found:
        unique.setdefault(str(c["url"]), c)
    return list(unique.values())[:MAX_CANDIDATES], problems


def best_authorized(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next(
        (c for c in candidates if c.get("authorized") and int(c.get("score") or 0) >= AVAILABLE_SCORE), None
    )
