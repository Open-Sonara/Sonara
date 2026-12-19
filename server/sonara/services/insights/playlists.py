"""Playlists and collections made of what Insights found (decisions §14.4, spec 58.39).

**Where the tracks come from** (:class:`Ask`): the recordings behind an answer (``items``: a dataset, a filter and a period), a
question ranked by track (``query``), or a widget of a report's run or of a dashboard's snapshot (``run_id`` and ``widget``),
as it was counted then.

**What is made.** ``static``: an ordinary private playlist. A recording this server has no file of is a slot with its title and
artist; ``playable`` leaves those out. ``into`` fills one of the person's own playlists again. ``collection``: a Sonara
Collection that wants these recordings, so what is missing can be looked for. ``smart``: a playlist that keeps itself up to
date. When rules of Sonara's smart playlists say exactly the same, it gets those (:func:`as_rules`), shown and edited like any
other; they follow the person's choice of versions, as every smart playlist does. Otherwise it keeps the question
(``smart_playlists.question``) and asks it again once a day (:func:`evaluate`).

A filter with NOT never becomes a rule: what a rule doesn't know and what a dataset doesn't know aren't the same tracks.

Whoever the playlist is for is asked as: their listening, their restrictions, their permissions at that moment. What they may
not see is left out and counted (``hidden``).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, InsightsDisabled, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import InsightsJob, InsightsReportRun, PlaylistEntry, Track, User
from sonara.services.insights import config as settings
from sonara.services.insights import frozen, jobs, preferences, registry, report_runs, reports, widgets
from sonara.services.insights.query import datasets, engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import MAX_LIMIT, InsightsQuery, ItemsRequest, Period
from sonara.services.insights.scope import as_person
from sonara.services.insights.widgets import Frame

__all__ = [
    "MAX_TRACKS",
    "Ask",
    "Items",
    "Made",
    "Rules",
    "as_rules",
    "create",
    "evaluate",
    "from_run",
    "later",
    "personal",
    "summary",
    "waits",
]

MAX_TRACKS = 5000
REFRESH_HOURS = 24
COLLECTION_AT_ONCE = 200  # more recordings than this are put into a collection by a job
PLAYLISTS, COLLECTIONS = "playlists.create", "collections.use"
OFF = "Insights is turned off, so this playlist stays as it is."
NOT_ALLOWED = "Your account may not use Insights any more, so this playlist stays as it is."
GONE = "Something this playlist asks for isn't in the library any more."


class Items(widgets.Strict):
    """The recordings behind an answer: whatever its dataset lists for this filter and period, in its order."""

    dataset: str = Field(min_length=1, max_length=64)
    filters: dict[str, Any] | None = None
    period: Period = Field(default_factory=lambda: Period(preset="last_30"))


class Ask(widgets.Strict):
    """What to make, and of what (see the module): exactly one of ``items``, ``query`` and ``run_id`` with ``widget``."""

    kind: Literal["static", "collection", "smart"] = "static"
    name: str | None = Field(default=None, max_length=200, description="Default: what it is made of")
    description: str = Field(default="", max_length=2000)
    limit: int = Field(default=100, ge=1, le=MAX_TRACKS, description="At most so many, the first ones")
    items: Items | None = None
    query: InsightsQuery | None = None
    run_id: uuid.UUID | None = None
    widget: str | None = Field(default=None, max_length=40)
    into: uuid.UUID | None = Field(
        default=None, description="static only: your own playlist to fill again. Its entries are replaced"
    )
    playable: bool = Field(default=False, description="Leave out what this server has no file of")


@dataclass(frozen=True)
class Rules:
    """Rules of a smart playlist that say exactly what a question says."""

    rules: dict[str, Any]
    sort: str = "plays_in_period"
    sort_direction: str = "desc"


@dataclass
class Made:
    """What was made. ``created``: False when ``into`` was filled again, ``changed``: False when it held the same already.
    ``added``: how many are in it now, ``without_file``: of them, those this server has no file of. ``hidden``: left out,
    because the account may not see them, ``skipped``: left out, because nothing but a name is known (collections) or
    they were to be left out. ``rules``: a smart playlist with rules of its own (None: not a smart one)."""

    kind: str
    name: str
    playlist_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    created: bool = True
    changed: bool = True
    added: int = 0
    without_file: int = 0
    hidden: int = 0
    skipped: int = 0
    rules: bool | None = None

    def out(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Found:
    """Recordings in their order: ``{track_id, external_recording_id, title, artist}``."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    hidden: int = 0
    name: str = ""

    @property
    def tracks(self) -> list[uuid.UUID]:
        return [t for r in self.rows if (t := r["track_id"]) is not None]


# --- rules that say the same ----------------------------------------------------------------------------------------------

_converters: dict[str, Callable[[Context, Items], Rules | None]] = {}
_Converter = Callable[[Context, Items], Rules | None]


def as_rules(dataset: str) -> Callable[[_Converter], _Converter]:
    """Decorator for whoever makes a dataset: the rules that list exactly the same tracks in the same order as its items do, or
    None. Never guess: None means the question is asked again once a day, which is always right."""

    def decorate(fn: _Converter) -> _Converter:
        _converters[dataset] = fn
        return fn

    return decorate


@as_rules("history_days")
@as_rules("listening")  # lists the same recordings in the same order
def _played(ctx: Context, items: Items) -> Rules | None:
    """Everything played in a period, the most played first."""
    from sonara.services.discovery.listening_rules import PERIOD_PRESETS

    preset = items.period.preset
    if (
        items.filters
        or items.period.spec is not None
        or (preset is not None and preset not in PERIOD_PRESETS)
    ):
        return None
    played = {"field": "plays_in_period", "op": "gt", "value": 0, "period": items.period.dump()}
    return Rules({"match": "all", "rules": [played]})


# --- reading the recordings -----------------------------------------------------------------------------------------------


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _recording(ident: str | None, title: str | None, artist: str | None) -> dict[str, Any]:
    """``ident``: a track's id, or a recording key (``t:``, ``x:`` or one made of names)."""
    kind, _, rest = (ident or "").partition(":")
    track_id = _uuid(ident) if not rest else _uuid(rest) if kind == "t" else None
    return {"track_id": track_id, "external_recording_id": _uuid(rest) if kind == "x" else None, "title": title, "artist": artist}  # fmt: skip


def _behind(ctx: Context, items: Items, limit: int) -> _Found:
    ask = ItemsRequest.model_validate(items.model_dump(by_alias=True, exclude_none=True))
    # in one go: each page of 200 would count everything again
    found = engine.items(ctx, ask.model_copy(update={"limit": limit}))
    rows = [{**_recording(i["key"], i["title"], i["artist"]), "track_id": _uuid(i["track_id"]) if i["track_id"] else None}
            for i in found["items"]]  # fmt: skip
    ds = datasets.get(items.dataset)
    return _Found(
        rows, found["hidden"], f"{ds.label if ds is not None else 'Tracks'}, {found['period']['label']}"
    )


def _track_column(result: Mapping[str, Any]) -> str | None:
    return next(
        (c["key"] for c in result["columns"] if c["kind"] == "dimension" and c["entity"] == "track"), None
    )


def _listed(result: Mapping[str, Any]) -> _Found:
    """The recordings an answer has rows of, each once."""
    key, found, seen = _track_column(result), _Found(), set()
    if key is None:
        return found
    for row in result["rows"]:
        named = row["keys"].get(key)
        if named is None:
            continue
        if named["id"] is None and named["label"] == frozen.HIDDEN:
            found.hidden += 1
            continue
        mark = named["id"] or (named["label"], named.get("detail"))
        if mark not in seen:
            seen.add(mark)
            found.rows.append(_recording(named["id"], named["label"], named.get("detail")))
    return found


def _ranked(ctx: Context, query: InsightsQuery, limit: int) -> _Found:
    """The answer to a question, as many of its rows as are wanted."""
    ds = datasets.get(query.dataset)
    if ds is not None:
        grouped = [d.entity for key in query.dimensions if (d := ds.dimension(key)) is not None]
        if "track" not in grouped:
            raise ValidationFailed(
                {"query.dimensions": ["group it by track, so there are tracks to put into a playlist"]}
            )
        if len(grouped) > 1:
            raise ValidationFailed({"query.dimensions": ["group it by track alone"]})
    found, offset = _Found(), query.offset
    hidden: list[int] = []
    while len(found.rows) < limit:
        size = min(MAX_LIMIT, limit - len(found.rows))
        asked = query.model_copy(update={"limit": size, "offset": offset, "compare": None, "other": False})
        answer = engine.answer(ctx, asked)
        found.rows += _listed(answer).rows
        hidden.append(next((w["count"] for w in answer["warnings"] if w["code"] == "hidden"), 0))
        offset += size
        total = answer["total_rows"]
        if offset >= total if total is not None else len(answer["rows"]) + hidden[-1] < size:
            break
    # what a dataset leaves out itself it says with every page: count that once
    found.hidden = sum(hidden) - (len(hidden) - 1) * min(hidden)
    return found


def _widget_of(run: InsightsReportRun, reader_id: uuid.UUID, widget_id: str | None) -> dict[str, Any]:
    """The answer of a widget that lists recordings (without an id: the first one), as this person got it."""
    if run.status != "ready":
        raise Conflict("This report isn't ready.", details={"reason": "not_ready", "status": run.status})
    answers = report_runs.answers_of(run, reader_id)
    if widget_id is not None:
        answers = [a for a in answers if a["id"] == widget_id]
        if not answers:
            raise NotFound("This widget isn't in the report.")
    for answer in answers:
        if (result := answer.get("result")) and _track_column(result) is not None:
            return dict(answer)
    what = (
        "This part of the report lists no tracks."
        if widget_id is not None
        else "No part of this report lists tracks."
    )
    raise Conflict(what, details={"reason": "no_recordings"})


def _kept(ctx: Context, run: InsightsReportRun, widget_id: str | None, limit: int) -> _Found:
    """What a widget of a run lists, as it was counted then and as this person may see it today."""
    answer = frozen.for_reader(ctx.db, ctx.user, run.user_id, [_widget_of(run, ctx.user_id, widget_id)])[0]
    found = _listed(answer["result"])
    del found.rows[limit:]
    title = str(answer.get("title") or "") or run.title
    found.name = ", ".join(filter(None, (title, reports.period_of(run, ctx.user_id).get("label"))))
    return found


def _source(ctx: Context, ask: Ask) -> _Found:
    if ask.items is not None:
        return _behind(ctx, ask.items, ask.limit)
    if ask.query is not None:
        found = _ranked(ctx, ask.query, ask.limit)
        with as_person(ctx.db, ctx.user):
            label = engine.span_for(ctx, datasets.get(ask.query.dataset), ask.query.period).label
        found.name = f"{widgets.title_of(widgets.Widget(type='table', query=ask.query.dump()))}, {label}"
        return found
    assert ask.run_id is not None
    run = report_runs.open_run(ctx.db, ctx.user, ask.run_id, via_key=ctx.via_key)
    return _kept(ctx, run, ask.widget, ask.limit)


# --- making one -----------------------------------------------------------------------------------------------------------


def _check(ctx: Context, ask: Ask) -> None:
    problems: dict[str, list[str]] = {}
    if sum(value is not None for value in (ask.items, ask.query, ask.run_id)) != 1:
        problems["items"] = ["give one of items, query and run_id"]
    if ask.widget is not None and ask.run_id is None:
        problems["widget"] = ["goes with a run_id"]
    if ask.into is not None and ask.kind != "static":
        problems["into"] = ["only a playlist that doesn't change by itself can be filled again"]
    if ask.playable and ask.kind == "collection":
        problems["playable"] = ["a collection is there to find what is missing"]
    if problems:
        raise ValidationFailed(problems)
    needed = COLLECTIONS if ask.kind == "collection" else PLAYLISTS
    if not ctx.user.has_permission(needed):
        raise Forbidden("You do not have permission to do that.", details={"missing": [needed]})


def create(ctx: Context, ask: Ask, *, source: str = "user") -> Made:
    """Make it now, for the person of ``ctx``. Raises QueryTooHeavy when counting takes longer than somebody waits: then
    :func:`later`. ``source``: ``user`` or ``flow``."""
    _check(ctx, ask)
    if ask.kind == "smart":
        return _smart(ctx, ask)
    found = _source(ctx, ask)
    skipped = 0
    if ask.playable:
        there = _available(ctx, found.tracks)
        kept = [r for r in found.rows if r["track_id"] in there]
        skipped, found.rows = len(found.rows) - len(kept), kept
    if not found.rows:
        if found.hidden or skipped:
            raise Conflict(
                "Nothing is left of it that could go into a playlist.", details={"reason": "nothing_left"}
            )
        raise Conflict("There are no tracks behind this.", details={"reason": "no_recordings"})
    name = _name(ask, found.name)
    made = (
        _collection(ctx, ask, name, found, source)
        if ask.kind == "collection"
        else _static(ctx, ask, name, found)
    )
    made.skipped += skipped
    return made


def from_run(
    db: Session,
    user: User,
    run: InsightsReportRun,
    widget_id: str | None = None,
    *,
    name: str | None = None,
    into: uuid.UUID | None = None,
    limit: int = 100,
) -> Made:
    """A playlist of what a widget of a run lists (without ``widget_id``: the first one that lists tracks), for automation.
    ``into``: that playlist of theirs is filled again."""
    ask = Ask(name=name, into=into, limit=limit, run_id=run.id, widget=widget_id)
    return create(engine.context(db, user, background=True), ask, source="flow")


def _name(ask: Ask, default: str) -> str:
    from sonara.services import playlists as playlist_service

    return playlist_service.import_name(ask.name, default[:200] or "Insights")[:200]


def _available(ctx: Context, track_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """Of these, the tracks that can be played and that this person may see."""
    if not track_ids:
        return set()
    with as_person(ctx.db, ctx.user):
        stmt = select(Track.id).where(in_values(Track.id, list(track_ids)), Track.available.is_(True))
        return set(ctx.db.scalars(stmt))


def _static(ctx: Context, ask: Ask, name: str, found: _Found) -> Made:
    from sonara.services.timemachine import playlists as reconstructed

    if ask.into is not None:
        return _refill(ctx, ask, ask.into, found)
    saved = reconstructed.save_playlist(ctx.db, ctx.user, name, ask.description, found.rows)
    if not saved["entries"]:
        raise Conflict("Your account may not see any of these tracks.", details={"reason": "nothing_left"})
    return Made("static", saved["name"], playlist_id=uuid.UUID(saved["playlist_id"]), added=saved["entries"],
                without_file=saved["slots"], hidden=found.hidden + saved["hidden"], skipped=saved["skipped"])  # fmt: skip


def _refill(ctx: Context, ask: Ask, playlist_id: uuid.UUID, found: _Found) -> Made:
    """Replace what is in one of the person's own playlists (with a revision of it, and under Vault's protection, first)."""
    from sonara.services import playlists as playlist_service
    from sonara.services.timemachine import playlists as reconstructed
    from sonara.services.vault import protection, revisions_playlists

    db, user = ctx.db, ctx.user
    playlist = playlist_service._locked(db, playlist_id)
    if playlist is None or playlist.owner_id != user.id:
        raise NotFound("Playlist not found.")
    if playlist.kind not in playlist_service.MANUAL_KINDS:
        raise Conflict("This playlist is filled by something else. Choose one you keep yourself, or make a new one.",
                       details={"reason": "not_fillable", "kind": playlist.kind})  # fmt: skip
    entries, hidden = reconstructed.bulk_entries(db, user, found.rows)
    entries = entries[: playlist_service.MAX_ENTRIES]
    if not entries:
        raise Conflict("Your account may not see any of these tracks.", details={"reason": "nothing_left"})
    made = Made("static", playlist.name, playlist_id=playlist.id, created=False, added=len(entries),
                without_file=sum(1 for e in entries if e.track_id is None), hidden=found.hidden + hidden)  # fmt: skip
    have = db.execute(
        select(PlaylistEntry.track_id, PlaylistEntry.external_recording_id, PlaylistEntry.title_snapshot)
        .where(PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)
    ).all()  # fmt: skip
    if [_mark(*row) for row in have] == [
        _mark(e.track_id, e.external_recording_id, e.title) for e in entries
    ]:
        made.changed = False
        return made
    operation = None
    if have:
        operation = protection.guard(db, "playlist.replace", actor_id=user.id, origin=protection.current_origin(),
                                     entities=[("playlist", str(playlist.id))],
                                     summary="Insights filling a playlist again")  # fmt: skip
    with revisions_playlists.replacing(db, playlist, user, "Before Insights filled it again"):
        db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
        db.flush()
        playlist_service.bulk_add_entries(db, playlist, entries, added_by_id=user.id)
        playlist_service.record_activity(db, playlist, None, "insights_updated", {"count": len(entries)})
        playlist_service._touch(db, playlist)
    if operation is not None:
        protection.finish(db, operation.id, status="completed")
    return made


def _mark(track_id: uuid.UUID | None, external_id: uuid.UUID | None, title: str | None) -> tuple[Any, ...]:
    return (track_id, external_id, title if track_id is None else None)


def _collection(ctx: Context, ask: Ask, name: str, found: _Found, source: str) -> Made:
    from sonara.services.collections import requirements
    from sonara.services.collections import service as collections

    there = set(found.tracks)
    if there:
        with as_person(ctx.db, ctx.user):
            there = set(ctx.db.scalars(select(Track.id).where(in_values(Track.id, list(there)))))
    wanted: list[dict[str, Any]] = []
    for row in found.rows:
        if row["track_id"] in there:
            wanted.append({"track_id": str(row["track_id"])})
        elif row["external_recording_id"] is not None:
            wanted.append({"external_recording_id": str(row["external_recording_id"])})
    if not wanted:
        raise Conflict("Only names are known of these recordings, and a collection needs more.",
                       details={"reason": "nothing_left"})  # fmt: skip
    made = collections.create(ctx.db, ctx.user, kind="recording_set", name=name, description=ask.description or None,
                              origin=source)  # fmt: skip
    rows = requirements.add(ctx.db, ctx.user, made, wanted, source=source)
    missing = sum(1 for item in wanted if "track_id" not in item)
    return Made("collection", made.name, collection_id=made.id, added=len(rows), without_file=missing,
                hidden=found.hidden, skipped=len(found.rows) - len(wanted))  # fmt: skip


def _smart(ctx: Context, ask: Ask) -> Made:
    from sonara.services.discovery import smart

    db, user = ctx.db, ctx.user
    items, query = ask.items, ask.query
    if ask.run_id is not None:
        query = _asked_by(
            report_runs.open_run(db, user, ask.run_id, via_key=ctx.via_key), user.id, ask.widget
        )
    equal = None
    if items is not None and (convert := _converters.get(items.dataset)) is not None:
        equal = convert(ctx, items)
    if equal is not None:
        config = smart.validate_config(db, rules=equal.rules, sort=equal.sort, sort_direction=equal.sort_direction,
                                       limit_tracks=ask.limit, limit_minutes=None)  # fmt: skip
        with as_person(db, user):
            label = engine.span_for(ctx, None, items.period).label if items is not None else ""
        name = _name(ask, f"Most played, {label}")
    else:
        config, name = _question(ctx, ask, items, query)
    playlist, sp = smart.create(db, user, name=name, description=ask.description, folder_id=None,
                                visibility="private", config=config, background=ctx.background)  # fmt: skip
    if equal is None and sp.error is not None and sp.refreshed_at is not None:
        # it can't be counted at all (a filter the tracks can't be listed by …): say so now instead of every day
        raise ValidationFailed({"query" if items is None else "items": [sp.error]})
    return Made(
        "smart", playlist.name, playlist_id=playlist.id, added=playlist.entry_count, rules=equal is not None
    )


def _question(ctx: Context, ask: Ask, items: Items | None, query: InsightsQuery | None) -> tuple[Any, str]:
    from sonara.services.discovery import smart

    if items is not None:
        question: dict[str, Any] = {"items": items.model_dump(mode="json", by_alias=True, exclude_none=True)}
        dataset, filters, period = items.dataset, items.filters, items.period
    else:
        assert query is not None
        question = {"query": query.model_copy(update={"compare": None, "limit": None, "offset": 0}).dump()}
        dataset, filters, period = query.dataset, query.filters, query.period
    with as_person(ctx.db, ctx.user):
        checked = engine.checked_filters(ctx, dataset, filters)
        ds = datasets.get(dataset)
        assert ds is not None
        refs.require(ctx, checked, ds.filter_fields())
        label = engine.span_for(ctx, ds, period).label
    name = (
        widgets.title_of(widgets.Widget(type="table", query=question["query"])) if items is None else ds.label
    )
    config = smart.Config({"match": "all", "rules": []}, "added", "desc", ask.limit, None, question=question)
    return config, _name(ask, f"{name}, {label}")


def _asked_by(run: InsightsReportRun, reader_id: uuid.UUID, widget_id: str | None) -> InsightsQuery:
    """The question behind a widget of a run, with the run's period and filters (one that moves, such as last week, goes on
    moving)."""
    answer = _widget_of(run, reader_id, widget_id)
    stored = reports.stored((run.data or {}).get("config"))
    widget = next((w for w in stored.widgets if w.id == answer["id"]), None)
    if widget is None or stored.period is None:
        raise Conflict("This part of the report lists no tracks.", details={"reason": "no_recordings"})
    return widgets.question(widget, Frame(stored.period, None, stored.filters))[0]


# --- asking again ---------------------------------------------------------------------------------------------------------


def _answers(db: Session, user: User) -> None:
    """Raise when Insights answers this person nothing: their playlists stay as they are then."""
    if not settings.enabled(db) or not preferences.get(db, user).enabled:
        raise InsightsDisabled(OFF)
    if not user.has_permission(registry.USE) or not user.has_permission(datasets.READ):
        raise Conflict(NOT_ALLOWED)


def evaluate(
    db: Session, owner: User, question: Mapping[str, Any], *, limit: int, background: bool = False
) -> list[tuple[uuid.UUID, int]]:
    """What a smart playlist's question finds now: ``(track, length in ms)`` in its order, only tracks that can be played and
    that the owner may see. Raises what the playlist then says (``smart_playlists.error``)."""
    _answers(db, owner)
    ctx = engine.context(db, owner, background=background)
    if question.get("items") is not None:
        items = Items.model_validate(question["items"])
        _still_there(ctx, items.dataset, items.filters)
        found = _behind(ctx, items, limit)
    else:
        query = InsightsQuery.model_validate(question["query"])
        _still_there(ctx, query.dataset, query.filters)
        found = _ranked(ctx, query, limit)
    if not found.rows:
        return []
    with as_person(db, owner):
        stmt = select(Track.id, Track.duration_ms).where(
            in_values(Track.id, found.tracks), Track.available.is_(True)
        )
        lengths = {track_id: duration or 0 for track_id, duration in db.execute(stmt)}
    return [(track_id, lengths[track_id]) for track_id in dict.fromkeys(found.tracks) if track_id in lengths]


def _still_there(ctx: Context, dataset: str, filters: dict[str, Any] | None) -> None:
    """A filter by something that was deleted would find nothing, and the playlist would be emptied."""
    ds = datasets.get(dataset)
    if ds is None:
        raise Conflict("What this playlist asks isn't on this server any more.")
    with as_person(ctx.db, ctx.user):
        if refs.missing(ctx, filters, ds.filter_fields()):
            raise Conflict(GONE)


def personal(question: Mapping[str, Any]) -> bool:
    """Whether a playlist that asks this tells whoever may open it something about its owner."""
    asked = question.get("items") or question.get("query") or {}
    ds = datasets.get(str(asked.get("dataset")))
    return ds is None or ds.scope == "personal"


def summary(db: Session, owner: User, question: Mapping[str, Any]) -> str:
    """What a playlist asks, in a few words for its owner ("Listening per day, this month, with a filter")."""
    ctx = engine.context(db, owner)
    asked = question.get("items") or question.get("query") or {}
    ds = datasets.get(str(asked.get("dataset")))
    if ds is None:
        return "Something this server doesn't have any more"
    name = ds.label
    if question.get("query") is not None:
        name = widgets.title_of(widgets.Widget(type="table", query=dict(asked)))
    try:
        with as_person(db, owner):
            label = engine.span_for(ctx, ds, Period.model_validate(asked.get("period"))).label
    except ValidationFailed:  # an era that was deleted
        label = "a period that is gone"
    return f"{name}, {label}{', with a filter' if asked.get('filters') else ''}"


# --- in a job -------------------------------------------------------------------------------------------------------------


def waits(ask: Ask) -> bool:
    """Whether making it takes longer than somebody should wait, whatever counting takes."""
    return ask.kind == "collection" and ask.limit > COLLECTION_AT_ONCE


def later(ctx: Context, ask: Ask, *, origin: str = "user", actor_id: uuid.UUID | None = None) -> InsightsJob:
    """Make it in a job (kind ``playlist``); its result has what :class:`Made` says."""
    _check(ctx, ask)
    if ask.run_id is not None:
        run = report_runs.open_run(ctx.db, ctx.user, ask.run_id, via_key=ctx.via_key)
        _widget_of(run, ctx.user_id, ask.widget)
    raw = ask.model_dump(mode="json", by_alias=True, exclude_none=True)
    return jobs.create(ctx.db, "playlist", user_id=ctx.user_id, params={"ask": raw},
                       origin=origin if origin in registry.JOB_ORIGINS else "system", actor_id=actor_id)  # fmt: skip


@jobs.handler("playlist")
def _make(job: jobs.JobContext) -> dict[str, Any]:
    ctx = engine.context(job.db, job.user, background=True)
    made = create(
        ctx, Ask.model_validate(job.params["ask"]), source="flow" if job.job.origin == "flow" else "user"
    )
    return {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in made.out().items() if k != "name"}
