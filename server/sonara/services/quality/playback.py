"""QS: runtime playback asset selection (§52.24) and adaptive modes (§52.25, decisions 21 and 23).

One selection function (:func:`select`, with :func:`pick` giving the copies too) used by ``streaming.respond`` and
``streaming.delivery`` (so ``/stream`` and ``/stream-info`` never disagree): the preferred asset's copies first
(``tracks.primary_audio_file_id``, which honours the pin), then, when every copy is unreachable and the listener's mode
allows it (``quality.alternate_asset_fallback``, on by default; the listener's own switch; never in "original"),
another present asset of the track, best first. Never a retired asset or a copy on a location with
``playback_allowed`` false (or a protected backup copy) unless a Quality manager asks for one asset on purpose
(``GET /audio-files/{id}/stream``). Unreachable means what the database, the circuit state and the local filesystem
say; nothing here contacts a provider, and an unreachable copy is never marked corrupt or missing. A quota or
allowance refusal is not unreachability: it never switches to another asset.

Adaptive modes (:data:`ADAPTIVE_MODES`) map onto the existing transcode qualities, per network (local or remote, from
``core/network.classify``) and the client's metered hint, and apply at track boundaries (each track is one stream
request; nothing switches mid-track). "custom" is the listener's own local and remote qualities, exactly as before
this phase, and is what a listener who never chose a mode gets. Measured-throughput adaptive streaming (HLS/DASH or a
client heuristic) isn't built. An administrator's playback allowance can still lower the quality when it runs low
(Phase 34), in every mode.

:func:`delivered` builds ``listening_events.delivered``: :func:`remember` keeps what the last stream request of a
track actually sent (in Redis, per listener and track), and the listening report reads it (:func:`delivered_for`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import AudioFile, UserPreferences
from sonara.services.quality.base import NotSupported

if TYPE_CHECKING:
    from sonara.models import Track, User
    from sonara.services.storage.media import Copy

logger = logging.getLogger(__name__)

ADAPTIVE_MODES = ("original", "highest_compatible", "balanced", "data_saver", "automatic", "custom")
# (local, remote) transcode quality of each mode; "custom" is the listener's own qualities (None here).
MODE_QUALITIES: dict[str, tuple[str, str]] = {
    "original": (
        "lossless",
        "lossless",
    ),  # never reduced: the original, or FLAC when the client can't play it
    "highest_compatible": ("original", "original"),  # the original whenever the client can play it
    "balanced": ("high", "standard"),
    "data_saver": ("data_saver", "data_saver"),
    "automatic": ("original", "standard"),  # a metered connection (the client's hint) gets data_saver
}
METERED_QUALITY = "data_saver"
DEFAULT_MODE = "custom"
FALLBACK_REASONS = ("preferred_unreachable", "previous_variant")
DELIVERED_TTL_S = 12 * 3600
_DELIVERED_KEY = "sonara:quality:delivered:{user}:{track}"


@dataclass(frozen=True, slots=True)
class PlaybackChoice:
    """What to play: the asset, the copy (None: the library file itself), whether it is a fallback to another asset
    (``fallback_reason``: "preferred_unreachable" …) and the transcode quality the mode maps to."""

    audio_file_id: uuid.UUID
    copy_id: uuid.UUID | None = None
    fallback: bool = False
    fallback_reason: str | None = None
    quality: str | None = None


@dataclass(frozen=True, slots=True)
class Policy:
    """A listener's playback policy: the mode and whether another asset may play when the preferred one can't be
    reached (their switch, the server setting, and never in "original")."""

    mode: str = DEFAULT_MODE
    alternate_assets: bool = True


@dataclass(frozen=True)
class Pick:
    """:func:`select`'s choice with what the stream path needs: the asset row, its stream copies (best first, already
    filtered) and the policy it was made under. ``authorized``: restricted copies were allowed (a manager's request
    for one asset)."""

    choice: PlaybackChoice
    audio: AudioFile
    found: list[Copy] = field(default_factory=list)
    policy: Policy = field(default_factory=Policy)
    authorized: bool = False


# --- policy and modes -----------------------------------------------------------------------------------------------


def _playback_prefs(prefs: UserPreferences | None) -> dict[str, Any]:
    raw = (prefs.preferences or {}).get("playback") if prefs is not None else None
    return raw if isinstance(raw, dict) else {}


def mode_of(prefs: UserPreferences | None) -> str:
    """The listener's playback mode (``preferences.playback.quality_mode``; "custom" when unset or unknown)."""
    value = _playback_prefs(prefs).get("quality_mode")
    return value if value in ADAPTIVE_MODES else DEFAULT_MODE


def policy(db: Session, user: User, *, mode: str | None = None) -> Policy:
    """The listener's policy (``mode`` overrides the stored one). Reads the preferences row only."""
    prefs = db.get(UserPreferences, user.id)
    chosen = mode if mode in ADAPTIVE_MODES else mode_of(prefs)
    own = _playback_prefs(prefs).get("alternate_assets")
    return Policy(mode=str(chosen), alternate_assets=own is not False and chosen != "original")


def mode_quality(mode: str | None, network: str | None, *, metered: bool = False) -> str | None:
    """The transcode quality a mode asks for on ``network`` ("local" when unknown); None for "custom" (the
    listener's own qualities apply). ``metered`` (the client says its connection is metered or saves data) only
    matters in "automatic"."""
    if mode not in MODE_QUALITIES:
        return None
    if mode == "automatic" and metered:
        return METERED_QUALITY
    local, remote = MODE_QUALITIES[mode]
    return remote if network == "remote" else local


def keep_mode(stored: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    """Keep ``playback.quality_mode`` and ``playback.alternate_assets`` when a player that doesn't know them (from
    before 1.8.0: it sends the playback preferences it knows) saves; a newer player always sends them (choosing
    "custom" rather than removing the mode)."""
    old = (stored or {}).get("playback")
    new = incoming.get("playback")
    if not isinstance(old, dict) or not isinstance(new, dict):
        return incoming
    kept = {k: old[k] for k in ("quality_mode", "alternate_assets") if k in old and k not in new}
    return {**incoming, "playback": {**new, **kept}} if kept else incoming


# --- selection ------------------------------------------------------------------------------------------------------


def _allowed_roots(db: Session) -> tuple[uuid.UUID, ...] | None:
    """The library folders a restricted listener may play from (None: any)."""
    from sonara.services import restrictions

    current = restrictions.current(db)
    return tuple(current.library_root_ids) if current is not None and current.library_root_ids else None


def reachable(found: list[Copy]) -> Copy | None:
    """The first copy that can be read now: a local file that exists, or a readable remote copy (healthy location,
    closed circuit, not archived). The database, the circuit state and the local filesystem only."""
    for c in found:
        if not c.readable:
            continue
        if c.local_path is not None:
            try:
                if c.local_path.is_file():
                    return c
            except OSError:  # an unreachable mount: unreachable, never corrupt
                continue
            continue
        return c
    return None


def _ranked(db: Session, track: Track, files: list[AudioFile]) -> list[AudioFile]:
    """The other assets best first: QP's evaluator under the track's effective profile (``tiers.sort_key``); until
    it's built, the catalog's own order (the query's), which is what ``refresh_availability`` uses today."""
    if len(files) < 2:
        return files
    try:
        from sonara.services.quality import facts, profiles, tiers

        profile = profiles.effective(db, [track.id])[track.id]
        known = facts.for_files(db, [a.id for a in files])
        keyed = [(tiers.sort_key(tiers.evaluate(known[a.id], profile), known[a.id]), i, a) for i, a in
                 enumerate(files) if a.id in known]  # fmt: skip
        return [a for _key, _i, a in sorted(keyed, key=lambda t: (t[0], t[1]))]
    except NotSupported:
        return files


def _alternates(db: Session, track: Track, preferred_id: uuid.UUID) -> list[AudioFile]:
    stmt = (
        sa_select(AudioFile)
        .where(AudioFile.track_id == track.id, AudioFile.status == "present", AudioFile.id != preferred_id)
        .order_by(AudioFile.lossless.desc(), AudioFile.bitrate_kbps.desc().nulls_last(), AudioFile.id)
    )
    roots = _allowed_roots(db)
    if roots is not None:
        stmt = stmt.where(AudioFile.library_root_id.in_(roots))
    return _ranked(db, track, list(db.scalars(stmt)))


def _fallback_enabled(db: Session, chosen: Policy) -> bool:
    if not chosen.alternate_assets:
        return False
    from sonara.services.quality.base import settings

    return bool(settings(db).alternate_asset_fallback)


def pick(db: Session, user: User, track: Track, *, network: str | None = None, mode: str | None = None,
         audio_file_id: uuid.UUID | None = None, metered: bool = False) -> Pick:  # fmt: skip
    """:func:`select` with the asset row and its stream copies. Raises like a stream request would when the track has
    no file (404); when nothing can be read it returns the preferred asset so the caller answers with the usual
    error (404 for a local file that's gone, 503/409 otherwise)."""
    from sonara.services.library import streaming
    from sonara.services.storage import media

    chosen = policy(db, user, mode=mode)
    quality = mode_quality(chosen.mode, network, metered=metered)
    net = network if network in ("local", "remote") else None
    if audio_file_id is not None:
        audio = db.get(AudioFile, audio_file_id)
        manager = user.has_permission("quality.manage")
        roots = _allowed_roots(db)
        if (
            audio is None
            or audio.track_id != track.id
            or audio.status not in ("present", "retired")
            or (audio.status == "retired" and not manager)
            or (roots is not None and audio.library_root_id not in roots)
        ):
            raise NotFound("This audio file isn't available.")
        found = media.copies(db, audio, purpose="stream", network=net, authorized=manager)  # type: ignore[arg-type]
        copy = reachable(found)
        return Pick(PlaybackChoice(audio.id, copy.copy_id if copy else None, quality=quality), audio, found, chosen,
                    authorized=manager)  # fmt: skip
    preferred = streaming.primary_file(db, track)
    found = media.copies(db, preferred, purpose="stream", network=net)  # type: ignore[arg-type]
    copy = reachable(found)
    if copy is not None or not _fallback_enabled(db, chosen):
        return Pick(PlaybackChoice(preferred.id, copy.copy_id if copy else None, quality=quality), preferred, found,
                    chosen)  # fmt: skip
    for alternate in _alternates(db, track, preferred.id):
        others = media.copies(db, alternate, purpose="stream", network=net)  # type: ignore[arg-type]
        other = reachable(others)
        if other is not None:
            logger.info("preferred asset unreachable; playing another asset of the recording",
                        extra={"track_id": str(track.id), "audio_file_id": str(alternate.id)})  # fmt: skip
            return Pick(PlaybackChoice(alternate.id, other.copy_id, fallback=True,
                                       fallback_reason="preferred_unreachable", quality=quality),
                        alternate, others, chosen)  # fmt: skip
    return Pick(PlaybackChoice(preferred.id, None, quality=quality), preferred, found, chosen)


def select(db: Session, user: User, track: Track, *, network: str | None = None, mode: str | None = None,
           audio_file_id: uuid.UUID | None = None, metered: bool = False) -> PlaybackChoice:  # fmt: skip
    """Choose the asset and copy to play. ``audio_file_id`` asks for one specific non-retired asset (QX's comparison;
    ``quality.use``). ``network`` "local"/"remote" (``core/network.classify``); ``mode`` of :data:`ADAPTIVE_MODES`
    (None: the listener's playback preference). ``metered``: the client's hint that its connection is metered."""
    return pick(
        db, user, track, network=network, mode=mode, audio_file_id=audio_file_id, metered=metered
    ).choice


def stream(db: Session, user: User, audio_file_id: uuid.UUID, request: Any, *, quality: str | None = None,
           bitrate: int | None = None, formats: str | None = None, device_id: uuid.UUID | None = None,
           proxy: bool = False, codec: str | None = None) -> Any:  # fmt: skip
    """``GET /audio-files/{id}/stream``: a response streaming one specific non-retired asset (QX's comparison and
    blind tests; ``quality.use`` + ``library.stream``), through ``streaming.respond``'s machinery (ranges,
    transcoding, Phase 34 budgets) with :func:`select`'s ``audio_file_id``. Never a retired asset or a backup-only
    copy unless the caller may manage Quality."""
    from sonara.services.library import browse, streaming

    audio = db.get(AudioFile, audio_file_id)
    if audio is None or audio.track_id is None:
        raise NotFound("This audio file isn't available.")
    track = browse.get_track(db, audio.track_id)  # the listener's restrictions apply
    return streaming.respond(db, track, request, user=user, quality=quality, bitrate=bitrate, formats=formats,
                             device_id=device_id, proxy=proxy, codec=codec if quality == "custom" else None,
                             audio_file_id=audio.id)  # fmt: skip


# --- what was delivered ---------------------------------------------------------------------------------------------


def delivered(choice: PlaybackChoice, *, codec: str | None, transcoded_quality: str | None, network: str | None,
              bit_depth: int | None = None, sample_rate_hz: int | None = None,
              lossless: bool | None = None) -> dict[str, Any]:  # fmt: skip
    """The ``listening_events.delivered`` document: ``{"audio_file_id", "codec", "lossless", "bit_depth",
    "sample_rate_hz", "transcoded", "quality", "network", "fallback"}`` (what was actually delivered, from 1.8.0 on).
    ``transcoded_quality``: the transcode's quality, None when the asset's own bytes were sent."""
    return {
        "audio_file_id": str(choice.audio_file_id),
        "codec": codec,
        "lossless": lossless,
        "bit_depth": bit_depth if lossless else None,
        "sample_rate_hz": sample_rate_hz,
        "transcoded": transcoded_quality is not None,
        "quality": transcoded_quality or "original",
        "network": network if network in ("local", "remote") else None,
        "fallback": bool(choice.fallback),
    }


def player_keys(device_id: uuid.UUID | None, player: str | None) -> list[str]:
    """The names one player goes by (:func:`remember`, :func:`delivered_for`): its device, and who streams as
    ``storage.enforce.session_key`` names it (the sign-in, the API key, the Subsonic app)."""
    named = [f"device:{device_id}" if device_id is not None else None, player]
    return list(dict.fromkeys(k for k in named if k))


def request_keys(request: Any, device_id: uuid.UUID | None) -> list[str]:
    """:func:`player_keys` of whoever makes a request."""
    from sonara.services.storage import enforce

    return player_keys(device_id, enforce.session_key(request, None)) if request is not None else []


def remember(
    user_id: uuid.UUID, track_id: uuid.UUID, document: dict[str, Any], *, players: Sequence[str] = ()
) -> None:
    """Keep what a stream request sent (per listener, track and player, for :data:`DELIVERED_TTL_S`; also once for the
    listener, with whose it was). Never raises: without Redis nothing is kept and the listening event's ``delivered``
    stays empty."""
    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):
        key = _DELIVERED_KEY.format(user=user_id, track=track_id)
        pipe = get_redis().pipeline()
        for player in players:
            pipe.set(f"{key}:{player}", json.dumps(document), ex=DELIVERED_TTL_S)
        pipe.set(key, json.dumps({"document": document, "players": list(players)}), ex=DELIVERED_TTL_S)
        pipe.execute()


def delivered_for(
    user_id: uuid.UUID, track_id: uuid.UUID, *, players: Sequence[str] = (), only_theirs: bool = False
) -> dict[str, Any] | None:
    """What the last stream request of this track sent this player (None: nothing known). When nothing was sent to it
    by name, the listener's last request of the track stands in, unless that was another player's: two devices may get
    the same song in different qualities. ``only_theirs``: no stand-in (a play from a copy on the device, or one told
    long after)."""
    from sonara.core.redis import get_redis

    key = _DELIVERED_KEY.format(user=user_id, track=track_id)
    try:
        raws = get_redis().mget([*(f"{key}:{player}" for player in players), key])
    except Exception:
        return None
    for raw in raws[:-1]:
        if (value := _document(raw)) is not None:
            return value
    general = _document(raws[-1])
    if general is None or only_theirs:
        return None
    if "document" not in general:
        return general  # written before 1.15
    if players and general.get("players"):
        return None  # another player's: this one's name wasn't among them
    document = general["document"]
    return document if isinstance(document, dict) else None


def _document(raw: Any) -> dict[str, Any] | None:
    try:
        value = json.loads(raw) if raw else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def stream_facts(db: Session, audio: AudioFile, *, lossless: bool) -> dict[str, Any]:
    """What ``/stream-info`` says about the asset's audio when it's delivered losslessly: its bit depth, the
    authenticity verdict (QA's analysis or a manager's override; None when not analysed) and whether it's verified
    lossless (decisions 5). A lossy delivery has none of them."""
    if not lossless:
        return {"bit_depth": None, "authenticity": None, "verified_lossless": False}
    from sonara.services.quality import facts

    known = facts.for_files(db, [audio.id]).get(audio.id)
    if known is None:
        return {"bit_depth": audio.bit_depth, "authenticity": None, "verified_lossless": False}
    verdict = known.authenticity.value if known.authenticity.provenance != "unknown" else None
    return {
        "bit_depth": audio.bit_depth,
        "authenticity": verdict,
        "verified_lossless": facts.verified_lossless(known),
    }


# --- a recording's storage and playback (the track Quality section) --------------------------------------------------


def track_storage(db: Session, user: User, track: Track) -> dict[str, Any]:
    """``GET /tracks/{id}/quality/storage``: each asset's copies (location names only for people who manage Quality
    or Storage, as everywhere in Quality) and stored streaming variants, and what a stream would play from inside and
    outside the local network (this selection, as the listener asking). Retired assets only for ``quality.manage``.
    Never a path or a link."""
    from sonara.models import AudioVariant, LibraryRoot, MediaAssetLocation, StorageLocation
    from sonara.services.quality.backups import sees_locations
    from sonara.services.storage import media
    from sonara.services.storage import variants as stored

    manager = user.has_permission("quality.manage")
    names = sees_locations(user)
    statuses = (
        ("present", "missing", "unreadable", "retired") if manager else ("present", "missing", "unreadable")
    )
    stmt = sa_select(AudioFile).where(AudioFile.track_id == track.id, AudioFile.status.in_(statuses))
    roots = _allowed_roots(db)
    if roots is not None:
        stmt = stmt.where(AudioFile.library_root_id.in_(roots))
    files = list(db.scalars(stmt.order_by(AudioFile.lossless.desc(), AudioFile.bitrate_kbps.desc().nulls_last(),
                                          AudioFile.id)))  # fmt: skip
    profiles = {p.key: p for p in stored.settings(db).variant_profiles}
    assets: list[dict[str, Any]] = []
    for audio in files:
        root = db.get(LibraryRoot, audio.library_root_id)
        copies: list[dict[str, Any]] = []
        if audio.status != "retired" and root is not None:
            location = db.get(StorageLocation, root.storage_location_id) if root.storage_location_id else None
            remote = media.is_remote_root(root)
            copies.append({"role": "primary", "state": audio.status, "kind": "remote" if remote else "library",
                           "location": (location.name if location is not None else root.name) if names else None,
                           "tier": location.tier if location is not None and remote else None,
                           "playback_allowed": True, "protected": False})  # fmt: skip
        for row in db.scalars(sa_select(MediaAssetLocation).where(
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
                MediaAssetLocation.state != "deleted").order_by(MediaAssetLocation.created_at)):  # fmt: skip
            location = db.get(StorageLocation, row.location_id)
            if location is None:
                continue
            copies.append({"role": row.role, "state": row.state,
                           "kind": "local" if media._is_local(db, location) else "remote",
                           "location": location.name if names else None, "tier": location.tier,
                           "playback_allowed": bool(location.playback_allowed) and not row.protected,
                           "protected": bool(row.protected)})  # fmt: skip
        variants: list[dict[str, Any]] = []
        for v in db.scalars(sa_select(AudioVariant).where(AudioVariant.audio_file_id == audio.id)
                            .order_by(AudioVariant.profile_key)):  # fmt: skip
            remote_copies = len(stored.remote_copies(db, v))
            p = profiles.get(v.profile_key)
            variants.append({"profile_key": v.profile_key, "label": p.label if p is not None else None,
                             "codec": v.codec, "bitrate_kbps": v.bitrate_kbps, "state": v.state,
                             "current": stored.is_current(v, audio, p if p is not None and p.enabled else None),
                             "origin": v.origin, "size_bytes": v.size_bytes,
                             "stored": "server" if v.local_path else ("location" if remote_copies else "none"),
                             "remote_copies": remote_copies})  # fmt: skip
        assets.append({"audio_file_id": audio.id, "status": audio.status,
                       "preferred": audio.id == track.primary_audio_file_id, "codec": audio.codec,
                       "lossless": bool(audio.lossless), "bitrate_kbps": audio.bitrate_kbps,
                       "sample_rate_hz": audio.sample_rate_hz, "bit_depth": audio.bit_depth,
                       "size_bytes": audio.size_bytes, "copies": copies, "variants": variants})  # fmt: skip
    plays: dict[str, Any] = {}
    for net in ("local", "remote"):
        try:
            chosen = pick(db, user, track, network=net)
        except NotFound:
            plays[net], plays[f"{net}_fallback"] = None, False
            continue
        readable = chosen.choice.fallback or reachable(chosen.found) is not None
        plays[net] = chosen.audio.id if readable else None
        plays[f"{net}_fallback"] = bool(chosen.choice.fallback)
    chosen_policy = policy(db, user)
    return {"track_id": track.id, "mode": chosen_policy.mode, "alternate_assets": _fallback_enabled(db, chosen_policy),
            "variants_enabled": stored.enabled(db), "assets": assets, "plays": plays}  # fmt: skip


__all__ = [
    "ADAPTIVE_MODES",
    "DEFAULT_MODE",
    "FALLBACK_REASONS",
    "MODE_QUALITIES",
    "Pick",
    "PlaybackChoice",
    "Policy",
    "delivered",
    "delivered_for",
    "keep_mode",
    "mode_of",
    "mode_quality",
    "pick",
    "policy",
    "reachable",
    "remember",
    "select",
    "stream",
    "stream_facts",
    "track_storage",
]
