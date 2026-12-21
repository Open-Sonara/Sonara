"""Search extras: phrase understanding results, more result groups, suggestions and recent searches."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.models import Album, Artist, Genre, Mood, Playlist, Tag, Track, User, UserPreferences
from sonara.schemas.common import Items, Schema
from sonara.schemas.library import TrackOut
from sonara.services.blend import config as blend_config
from sonara.services.blend import service as blends
from sonara.services.discovery import query as phrase
from sonara.services.discovery import rules as rule_engine
from sonara.services.library.text import fold, search_key
from sonara.services.playlists import visible_clause

router = APIRouter(prefix="/search", tags=["library"])
Viewer = Annotated[User, Depends(require("library.view"))]
MAX_RECENT = 20


class Chip(Schema):
    label: str
    words: str
    condition: dict[str, Any]


class Interpretation(Schema):
    chips: list[Chip]
    text: str
    matched: int
    tracks: list[TrackOut]


class NamedRef(Schema):
    id: uuid.UUID
    name: str
    kind: str | None = None
    track_count: int | None = None


class PresetHit(Schema):
    """A Visualizer preset: named by a reference (``builtin:aurora``), not by an id."""

    ref: str
    name: str
    category: str
    preview_url: str | None


class ExtrasOut(Schema):
    query: str
    interpretation: Interpretation | None
    playlists: list[NamedRef]
    genres: list[NamedRef]
    moods: list[NamedRef]
    tags: list[NamedRef]
    blends: list[NamedRef] = Field(description="Your own Blends by name (empty while Blend is off).")
    insights_dashboards: list[NamedRef] = Field(
        description="Your own Insights dashboards by name (empty while Insights is off for the server or for you)."
    )
    insights_reports: list[NamedRef] = Field(
        description="Your own Insights reports by name, as the dashboards."
    )
    visualizer_presets: list[PresetHit] = Field(
        description="Visualizer presets you can use by name, description, author or tag, with library.stream; empty while "
        "the Visualizer is off for the server or for you."
    )


class Suggestion(Schema):
    type: str
    id: uuid.UUID
    label: str


class RecentIn(Schema):
    query: str = Field(min_length=1, max_length=200)


def interpret(db: Session, user: User, q: str, *, limit: int = 50) -> Interpretation | None:
    parsed = phrase.parse(db, q)
    if not parsed.conditions:
        return None
    condition = rule_engine.compile_rules(db, parsed.rules, user.id)
    base = select(Track).where(Track.available.is_(True), condition)
    matched = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    tracks = list(db.scalars(base.order_by(Track.title_normalized, Track.id).limit(limit)).unique())
    return Interpretation(
        chips=[Chip(label=c.label, words=c.words, condition=c.condition) for c in parsed.conditions],
        text=parsed.text, matched=matched, tracks=track_outs(db, user, tracks),
    )  # fmt: skip


def _insights(db: Session, user: User, q: str) -> tuple[list[NamedRef], list[NamedRef]]:
    from sonara.services.insights import config, dashboards, preferences, registry, reports

    if (
        not user.has_permission(registry.USE)
        or not config.enabled(db)
        or not preferences.get(db, user).enabled
    ):
        return [], []
    return ([NamedRef(id=d.id, name=d.name) for d in dashboards.search(db, user, q)],
            [NamedRef(id=r.id, name=r.name, kind=r.scope) for r in reports.search(db, user, q)])  # fmt: skip


def _visualizer(db: Session, user: User, q: str) -> list[PresetHit]:
    from sonara.services.visualizer import preferences, presets

    if not preferences.available(db, user):
        return []
    found, _ = presets.listing(db, user, presets.Query(q=q[:100], limit=10))
    return [
        PresetHit(ref=f.ref, name=f.name, category=f.category, preview_url=presets.preview_url(f))
        for f in found
    ]


@router.get("/extras", response_model=ExtrasOut)
def extras(
    db: DB, user: Viewer, q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ExtrasOut:  # fmt: skip
    """What a phrase was understood as (with matching tracks), and playlists, genres, moods, tags, your Blends, your
    Insights dashboards and reports and Visualizer presets by name."""
    key = search_key(q)
    pattern = f"%{key}%"
    playlists = list(db.scalars(
        select(Playlist).where(visible_clause(user), func.lower(Playlist.name).like(pattern))
        .order_by(Playlist.name).limit(10)))  # fmt: skip
    genres = list(
        db.scalars(select(Genre).where(func.lower(Genre.name).like(pattern)).order_by(Genre.name).limit(10))
    )
    moods = list(
        db.scalars(select(Mood).where(func.lower(Mood.name).like(pattern)).order_by(Mood.position).limit(10))
    )
    tags = list(
        db.scalars(
            select(Tag).where(Tag.slug.like(f"%{key.replace(' ', '-')}%")).order_by(Tag.name).limit(10)
        )
    )
    dashboards, reports = _insights(db, user, q)
    return ExtrasOut(
        query=q,
        interpretation=interpret(db, user, q, limit=limit),
        playlists=[NamedRef(id=p.id, name=p.name, kind=p.kind, track_count=p.entry_count) for p in playlists],
        genres=[NamedRef(id=g.id, name=g.name) for g in genres],
        moods=[NamedRef(id=m.id, name=m.name, kind=m.kind) for m in moods],
        tags=[NamedRef(id=t.id, name=t.name) for t in tags],
        blends=[NamedRef(id=b.id, name=b.name, kind=b.type) for b in blends.search(db, user, q)]
        if blend_config.enabled(db)
        else [],
        insights_dashboards=dashboards,
        insights_reports=reports,
        visualizer_presets=_visualizer(db, user, q),
    )


@router.get("/suggest", response_model=Items[Suggestion])
def suggest(
    db: DB, _: Viewer, q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> Items[Suggestion]:  # fmt: skip
    """Completions that start with what was typed: artists, albums, tracks, genres and moods."""
    prefix = fold(q).strip()
    if not prefix:
        return Items(items=[])
    starts = f"{prefix}%"
    out: list[Suggestion] = []
    queries: list[tuple[str, Any]] = [
        (
            "artist",
            select(Artist.id, Artist.name)
            .where(Artist.name_normalized.like(starts))
            .order_by(Artist.sort_name),
        ),
        (
            "album",
            select(Album.id, Album.title).where(Album.title_normalized.like(starts)).order_by(Album.title),
        ),
        (
            "track",
            select(Track.id, Track.title)
            .where(Track.available.is_(True), Track.title_normalized.like(starts))
            .order_by(Track.title),
        ),
        (
            "genre",
            select(Genre.id, Genre.name).where(func.lower(Genre.name).like(starts)).order_by(Genre.name),
        ),
        (
            "mood",
            select(Mood.id, Mood.name).where(func.lower(Mood.name).like(starts)).order_by(Mood.position),
        ),
    ]
    for kind, stmt in queries:
        for ident, label in db.execute(stmt.limit(limit)).all():
            if label.lower() not in {s.label.lower() for s in out}:
                out.append(Suggestion(type=kind, id=ident, label=label))
    return Items(items=out[:limit])


def _prefs(db: Session, user: User) -> UserPreferences:
    prefs = db.get(UserPreferences, user.id)
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        db.add(prefs)
        db.flush()
    return prefs


@router.get("/recent", response_model=Items[str])
def recent(db: DB, user: Viewer) -> Items[str]:
    prefs = db.get(UserPreferences, user.id)
    items = (prefs.preferences or {}).get("recent_searches", []) if prefs else []
    return Items(items=[str(i) for i in items][:MAX_RECENT])


@router.post("/recent", response_model=Items[str])
def remember(body: RecentIn, db: DB, user: Viewer) -> Items[str]:
    prefs = _prefs(db, user)
    query = " ".join(body.query.split())
    current = [
        q for q in (prefs.preferences or {}).get("recent_searches", []) if str(q).lower() != query.lower()
    ]
    prefs.preferences = {**(prefs.preferences or {}), "recent_searches": [query, *current][:MAX_RECENT]}
    db.flush()
    return Items(items=prefs.preferences["recent_searches"])


@router.delete("/recent", status_code=status.HTTP_204_NO_CONTENT)
def forget(db: DB, user: Viewer) -> Response:
    prefs = _prefs(db, user)
    prefs.preferences = {k: v for k, v in (prefs.preferences or {}).items() if k != "recent_searches"}
    return Response(status_code=status.HTTP_204_NO_CONTENT)
