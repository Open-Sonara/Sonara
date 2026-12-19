"""What a statistics card says (§58.40), counted for one person: :func:`build` answers a :class:`CardAsk`. **Owned by IF.**

``hide`` (on unless somebody turns it off) counts through the door for others (``outside.scope_for``): nothing from private
sessions, of hidden artists or playlists, so the picture can be passed on without saying something nobody should know.
``outside_only=True`` is for what is readable without an account: it refuses what isn't meant for that, and stays silent
below ``outside.MIN_PLAYS`` plays. Both give a :class:`Built`: the content, or the reason why there is none
(:data:`REASONS`).

Content names pictures by their place ("p0", "p1"); :attr:`Built.pictures` says which artwork that is, and
:attr:`Built.names` which track or artist stands where, for recipients who may not see all of them. Both stay on the server.
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal, get_args
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Track, TrackArtist, User
from sonara.models.insights import CARD_KINDS
from sonara.services import statistics
from sonara.services.analytics.breakdown import breakdowns, means
from sonara.services.analytics.catalog import FullCatalog, FullFacts
from sonara.services.insights import outside, scope
from sonara.services.insights.query import engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Period
from sonara.services.timemachine import history
from sonara.services.timemachine.history import SourceFilter

if TYPE_CHECKING:
    from sonara.services.insights.render.cards import CardContent, Fact
    from sonara.services.insights.render.spec import ChartSpec

__all__ = ["KINDS", "REASONS", "SHARE_DAYS", "Built", "CardAsk", "build", "check_outside", "period_text"]

Kind = Literal["favorite_track", "favorite_artist", "top_tracks", "top_artists", "listening_time", "genres", "heatmap",
               "discovery", "achievement", "taste_profile", "blend"]  # fmt: skip
assert get_args(Kind) == CARD_KINDS
#: What else two kinds are called: the functions that draw them and Sonara Flow's card action say it like this.
ALIASES = {"genre_distribution": "genres", "blend_numbers": "blend"}

SHARE_DAYS = 28  # percentages and patterns that others see cover at least this many days
MIN_KNOWN = 0.5  # a tempo, a decade or a mood is said when at least half of the plays have one
EARLIEST = date(1900, 1, 1)

#: What each kind is called and shows, for who chooses one. Visitors read the names too, so they say "you" to nobody.
KINDS: dict[str, tuple[str, str]] = {
    "favorite_track": ("Favorite track", "The track you played most."),
    "favorite_artist": ("Favorite artist", "The artist you played most."),
    "top_tracks": ("Top tracks", "Up to ten tracks, the most played first."),
    "top_artists": ("Top artists", "Up to ten artists, the most played first."),
    "listening_time": ("Listening time", "How long you listened, with plays, tracks and artists."),
    "genres": ("Genres", "How your plays spread over genres."),
    "heatmap": ("Days and hours", "When you listen: days of the week and hours of the day."),
    "discovery": ("Discoveries", "How much you heard for the first time."),
    "achievement": ("Achievement", "One of your achievements, with its date."),
    "taste_profile": ("Taste profile", "Your main genres, and the decade, tempo and mood of what you play."),
    "blend": ("Blend", "Numbers of a Blend you take part in. Only for yourself: the others didn't agree to show them."),
}  # fmt: skip
assert tuple(KINDS) == CARD_KINDS

#: Why there is no card, in words for the person it is about
REASONS: dict[str, str] = {
    "no_days": "Others don't see anything of this time yet, because of the delay.",
    "no_plays": "Nothing was played in this time.",
    "not_enough": f"This needs at least {outside.MIN_PLAYS} plays in its time.",
    "too_short": f"Others see this only for at least {SHARE_DAYS} days.",
    "no_length": "None of these plays has a known length.",
    "no_genres": "None of these plays has a known genre.",
    "no_hours": "These plays only say which day they were on, not at what hour.",
    "no_before": "Nothing was played before this time, so everything in it would be new. Choose a time that starts later.",
    "nothing_new": "Nothing was played for the first time in this time.",
    "gone": "This isn't there any more.",
    "own_only": "This achievement is only for yourself: others couldn't be shown what it rests on.",
}


class CardAsk(BaseModel):
    """Which card. ``limit``: entries of a ranking. ``unit``: what a favorite or a ranking goes by. ``hide``: leave out what
    you hide from others. ``include_imported``: count imported history (not given: as in Statistics for a card that hides
    nothing, otherwise not). ``subject_id``: the achievement or the Blend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Kind
    period: Period = Field(default_factory=lambda: Period(preset="last_month"))
    limit: int = Field(default=5, ge=1, le=10)
    unit: Literal["plays", "listened_ms"] = "plays"
    hide: bool = True
    include_imported: bool | None = None
    subject_id: uuid.UUID | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _same(cls, value: Any) -> Any:
        return ALIASES.get(value, value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _about_something(self) -> CardAsk:
        if (self.kind in ("achievement", "blend")) != (self.subject_id is not None):
            raise ValueError(
                "subject_id names the achievement or the Blend of a card about one, and only there"
            )
        return self

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass
class Built:
    """``content``: ``CardContent`` as JSON, None with a ``reason``. ``first``, ``last``: the days it counted (``first`` None:
    all of them up to ``last``); it goes when plays of these days are deleted. ``pictures``:
    artwork ids by the names in the content. ``names``: ``[{"place", "kind", "id"}]``. ``basis``: what the numbers rest on."""

    content: dict[str, Any] | None = None
    reason: str | None = None
    first: str | None = None
    last: str | None = None
    pictures: dict[str, str] = field(default_factory=dict)
    names: list[dict[str, str]] = field(default_factory=list)
    basis: dict[str, Any] = field(default_factory=dict)

    def dump(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def load(cls, raw: dict[str, Any]) -> Built:
        return cls(**raw)

    @property
    def message(self) -> str | None:
        return REASONS[self.reason] if self.reason is not None else None


class _Nothing(Exception):
    """There is no card, for this reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- words --------------------------------------------------------------------------------------------------------------


def period_text(first: date, last: date, *, since: bool = False) -> str:
    """The days in words that stay true later: ``May 2026``, ``2025``, ``1 to 18 March 2026``. ``since``: all of them up
    to now ("Since March 2019")."""
    month = calendar.month_name
    if since:
        return f"Since {month[first.month]} {first.year}"
    if first == last:
        return f"{first.day} {month[first.month]} {first.year}"
    ends = calendar.monthrange(last.year, last.month)[1] == last.day
    if first.day == 1 and ends and first.year == last.year:
        if first.month == last.month:
            return f"{month[first.month]} {first.year}"
        if (first.month, last.month) == (1, 12):
            return str(first.year)
        return f"{month[first.month]} to {month[last.month]} {last.year}"
    end = f"{last.day} {month[last.month]} {last.year}"
    if first.year != last.year:
        return f"{first.day} {month[first.month]} {first.year} to {end}"
    return (
        f"{first.day} to {end}" if first.month == last.month else f"{first.day} {month[first.month]} to {end}"
    )


def _percent(part: int, whole: int) -> str:
    """How much of it is known: never rounded up to all of it or down to nothing."""
    return f"{min(99, max(1, round(100 * part / whole)))}%"


def _n(count: int, one: str) -> str:
    return f"{count:,} {one}" if count == 1 else f"{count:,} {one}s"


# --- counting -----------------------------------------------------------------------------------------------------------


def _context(db: Session, user: User, ask: CardAsk, now: datetime | None) -> Context:
    """What the card's question is asked with: through the door for others, or as the person's own Statistics."""
    if ask.hide:
        return outside.OutsideContext(db, user, include_imported=bool(ask.include_imported), now=now)
    ctx = Context(db, user, now=now)
    if ask.include_imported is False:
        ctx.history = replace(ctx.history, sources=SourceFilter(imported=False))
    return ctx


def check_outside(ask: CardAsk) -> None:
    """Refuse what can't be shown without an account, whoever asks."""
    if ask.kind == "blend":
        raise ValidationFailed(
            {
                "card.kind": [
                    "A Blend's numbers are also its other participants'. They can't be shown to others."
                ]
            }
        )
    if not ask.hide:
        raise ValidationFailed(
            {"card.hide": ["What you hide from others can't be part of something others see."]}
        )
    if ask.period.spec is not None:
        raise ValidationFailed({"card.period": ["Choose a month, a year or dates for something others see."]})


class _Card:
    """One card being counted."""

    def __init__(self, ctx: Context, ask: CardAsk, span: periods.Span, *, outside_only: bool) -> None:
        self.ctx, self.ask, self.span, self.outside = ctx, ask, span, outside_only
        self.db, self.sc = ctx.db, ctx.history
        days = statistics.days_period("custom", span.first, span.last, ZoneInfo(self.sc.tz))
        self.r = statistics.Reading(ctx.db, ctx.user, days, sc=self.sc)
        self.built = Built(first=span.first.isoformat(), last=span.last.isoformat())
        self.notes: list[str] = []
        self.known_from: date | None = None  # the first play, when the history begins inside this time
        self.catalog = FullCatalog(ctx.db)

    @property
    def rest(self) -> dict[str, Any]:
        """What every kind has: its time in words and up to two notes."""
        text = period_text(self.span.first, self.span.last, since=self.span.kind == "lifetime")
        return {"period": text, "notes": self.notes[:2]}

    @property
    def by_time(self) -> bool:
        return self.ask.unit == "listened_ms"

    # what it needs

    def look(self) -> None:
        """The plays of the time, and where they are from."""
        counts = self.r.counts
        here = replace(self.sc, sources=SourceFilter(imported=False))
        native = sum(d.plays for d in history.days(self.db, here, self.span.first, self.span.last))
        self.built.basis = {
            "plays": counts.plays, "listened_ms": counts.listened_ms, "imported_plays": counts.plays - native,
            "unknown_length": counts.unknown_plays, "coverage": None, "estimated": False,
        }  # fmt: skip
        if not counts.plays:
            raise _Nothing("no_plays")
        if self.outside and counts.plays < outside.MIN_PLAYS:
            raise _Nothing("not_enough")

    def look_at_shares(self) -> None:
        """Percentages of a handful of plays say nothing, or too much."""
        if self.r.counts.plays < outside.MIN_PLAYS:
            raise _Nothing("not_enough")
        if self.outside and self.span.days < SHARE_DAYS:
            raise _Nothing("too_short")

    def before(self) -> bool:
        """Whether anything was played before this time."""
        end = self.span.first - timedelta(days=1)
        return bool(history.recordings(self.db, self.sc, EARLIEST, end, limit=1, brief=True))

    def look_at_start(self) -> None:
        """Say where the history begins when that is inside this time."""
        if self.span.kind == "lifetime":
            return
        first = min(day for day, counts in self.r.days.items() if counts.plays)
        if (first - self.span.first).days > max(2, self.span.days // 10) and not self.before():
            self.known_from = first
            self.notes.append(f"Counted from {first.day} {calendar.month_name[first.month]} {first.year}.")

    def coverage(self, known: int, whole: int, what: str) -> None:
        """Say how much of it a number rests on."""
        self.built.basis["coverage"] = round(known / whole, 4) if whole else None
        if known < whole:
            self.notes.append(f"{_percent(known, whole)} of the plays {what}.")

    # pictures and names

    def picture(self, artwork_id: uuid.UUID | None) -> str | None:
        if artwork_id is None:
            return None
        for name, found in self.built.pictures.items():
            if found == str(artwork_id):
                return name
        name = f"p{len(self.built.pictures)}"
        self.built.pictures[name] = str(artwork_id)
        return name

    def named(self, place: str, kind: str, ident: uuid.UUID) -> None:
        self.built.names.append({"place": place, "kind": kind, "id": str(ident)})

    def tracks(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
        """Titles, artists and covers."""
        rows = self.db.execute(
            select(Track.id, Track.title, Album.artwork_id)
            .outerjoin(Album, Album.id == Track.album_id)
            .where(in_values(Track.id, list(ids)))
        ).all()
        names: dict[uuid.UUID, list[str]] = {}
        for track_id, name in self.db.execute(
            select(TrackArtist.track_id, Artist.name)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(in_values(TrackArtist.track_id, list(ids)), TrackArtist.role.in_(("primary", "featured")))
            .order_by(TrackArtist.track_id, TrackArtist.position)
        ):
            names.setdefault(track_id, []).append(name)
        return {
            i: {"title": title, "artists": ", ".join(dict.fromkeys(names.get(i, []))), "artwork": art}
            for i, title, art in rows
        }

    def top_tracks(self, limit: int) -> list[statistics.TrackStat]:
        top = self.r.top_tracks("time" if self.by_time else "plays", limit)
        if not top:
            raise _Nothing("no_length" if self.by_time else "no_plays")
        return top

    def top_artists(self, limit: int) -> list[tuple[Artist, history.EntityCount]]:
        items = self.r.artists.items
        if self.by_time:
            items = sorted((i for i in items if i.listened_ms), key=lambda i: (-i.listened_ms, -i.plays))
        chosen = items[:limit]
        rows = self.db.scalars(select(Artist).where(Artist.id.in_([i.id for i in chosen])))
        found = {a.id: a for a in rows}
        top = [(found[i.id], i) for i in chosen if i.id in found]
        if not top:
            raise _Nothing("no_length" if self.by_time and self.r.artists.items else "no_plays")
        return top

    # the kinds

    def make(self) -> CardContent:
        from sonara.services.insights.render import cards

        self.look()
        content: CardContent = getattr(self, f"_{self.ask.kind}")(cards)
        return content

    def _favorite_track(self, cards: Any) -> Any:
        best = self.top_tracks(1)[0]
        about = self.tracks([best.track_id])[best.track_id]
        self.look_at_start()
        self.named("lead", "track", best.track_id)
        return cards.favorite_track(title=about["title"], artists=about["artists"], plays=best.plays,
                                    listened_ms=best.listening_ms or None, picture=self.picture(about["artwork"]),
                                    **self.rest)  # fmt: skip

    def _favorite_artist(self, cards: Any) -> Any:
        artist, counted = self.top_artists(1)[0]
        self.look_at_start()
        self.named("lead", "artist", artist.id)
        return cards.favorite_artist(artist=artist.name, plays=counted.plays, listened_ms=counted.listened_ms or None,
                                     tracks=counted.recordings, picture=self.picture(artist.artwork_id),
                                     **self.rest)  # fmt: skip

    def _top_tracks(self, cards: Any) -> Any:
        top = self.top_tracks(self.ask.limit)
        about = self.tracks([t.track_id for t in top])
        self.look_at_start()
        rows = []
        for n, t in enumerate(top):
            self.named(f"entries.{n}", "track", t.track_id)
            rows.append({"title": about[t.track_id]["title"], "detail": about[t.track_id]["artists"],
                         "value": t.listening_ms if self.by_time else t.plays,
                         "picture": self.picture(about[t.track_id]["artwork"])})  # fmt: skip
        return cards.top_tracks(rows, unit="ms" if self.by_time else "plays", **self.rest)

    def _top_artists(self, cards: Any) -> Any:
        top = self.top_artists(self.ask.limit)
        self.look_at_start()
        rows = []
        for n, (artist, counted) in enumerate(top):
            self.named(f"entries.{n}", "artist", artist.id)
            rows.append({"title": artist.name, "value": counted.listened_ms if self.by_time else counted.plays,
                         "picture": self.picture(artist.artwork_id)})  # fmt: skip
        return cards.top_artists(rows, unit="ms" if self.by_time else "plays", **self.rest)

    def _listening_time(self, cards: Any) -> Any:
        counts = self.r.counts
        if not counts.listened_ms:
            raise _Nothing("no_length")
        self.look_at_start()
        if counts.unknown_plays:
            self.coverage(counts.plays - counts.unknown_plays, counts.plays, "have a known length")
        return cards.listening_time(listened_ms=counts.listened_ms, plays=counts.plays, tracks=len(self.r.played),
                                    artists=self.r.artists.total, trend=self._trend(), **self.rest)  # fmt: skip

    def _trend(self) -> ChartSpec | None:
        """Listening time by day, week, month or year, whichever gives a readable number of bars."""
        from sonara.services.insights.render.spec import ChartSpec, Series

        days = self.span.days
        grain: periods.Grain = (
            "day" if days <= 31 else "week" if days <= 190 else "month" if days <= 1100 else "year"
        )
        starts = self.ctx.week_starts
        listened: dict[str, int] = {}
        unknown: set[str] = set()
        for day, counts in self.r.days.items():
            at = periods.bucket(grain, day, starts)
            listened[at] = listened.get(at, 0) + counts.listened_ms
            if counts.unknown_plays:
                unknown.add(at)
        labels: list[str] = []
        values: list[float | None] = []
        years = self.span.first.year != self.span.last.year
        for at in periods.buckets(grain, self.span.first, self.span.last, starts):
            first, last = periods.bucket_span(grain, at)
            month = calendar.month_abbr[first.month]
            if grain == "year":
                labels.append(str(first.year))
            elif grain == "month":
                labels.append(f"{month} {first.year}" if years else month)
            else:
                labels.append(f"{first.day} {month}")
            heard = listened.get(at, 0)
            too_early = self.known_from is not None and last < self.known_from
            values.append(None if too_early or (not heard and at in unknown) else float(heard))
        if len(labels) < 2:
            return None
        return ChartSpec(kind="bars", unit="ms", labels=tuple(labels), series=(Series(values=tuple(values)),),
                         ordered=True)  # fmt: skip

    @cached_property
    def facts(self) -> dict[uuid.UUID, FullFacts]:
        return self.catalog.facts(self.r.visible.tracks)

    def genre_parts(self) -> list[tuple[str, float]]:
        """Genres with their part of all genres' plays (a track with two counts for both), the largest first."""
        self.look_at_shares()
        top = self.r.top_genres(None)["items"]
        if not top:
            raise _Nothing("no_genres")
        self.look_at_start()
        genres = breakdowns(self.r.visible.tracks, self.facts, ("genres",))["genres"]
        self.coverage(genres.known_plays, genres.plays, "have a known genre")
        total = sum(g["plays"] for g in top)
        return [(g["genre"].name, g["plays"] / total) for g in top]

    def _genres(self, cards: Any) -> Any:
        from sonara.services.insights.render.spec import ChartSpec, Series

        parts = self.genre_parts()
        shown = parts[:6] if len(parts) > 7 else parts
        rows = [(name, round(part, 4)) for name, part in shown]
        if len(parts) > len(shown):
            rows.append(("Other", round(sum(part for _, part in parts[len(shown) :]), 4)))
        chart = ChartSpec(kind="donut", unit="share", labels=tuple(name for name, _ in rows),
                          series=(Series(values=tuple(part for _, part in rows)),))  # fmt: skip
        return cards.genre_distribution(chart, **self.rest)

    def _heatmap(self, cards: Any) -> Any:
        from sonara.services.insights.render.cards import Fact
        from sonara.services.insights.render.spec import HOURS, WEEKDAYS, ChartSpec, Series

        if self.outside:
            self.look_at_shares()
        table = [[0] * 24 for _ in WEEKDAYS]
        for group in history.hours(self.db, self.sc, self.span.first, self.span.last, by=("weekday", "hour")):
            weekday, hour = group.by
            if hour != history.NO_HOUR:
                table[weekday - 1][hour] += group.plays
        timed = sum(map(sum, table))
        if not timed:
            raise _Nothing("no_hours")
        if self.outside and timed < outside.MIN_PLAYS:
            raise _Nothing("not_enough")
        self.look_at_start()
        self.coverage(timed, self.r.counts.plays, "say at what hour they were")
        by_day = [sum(row) for row in table]
        by_hour = [sum(row[hour] for row in table) for hour in range(24)]
        day, hour = by_day.index(max(by_day)), by_hour.index(max(by_hour))
        # Others see parts of the whole in whole percents, not how many plays an hour had.
        values = [[round(n / timed, 2) if self.outside else float(n) for n in row] for row in table]
        chart = ChartSpec(
            kind="heatmap", unit="share" if self.outside else "plays", labels=tuple(name for _, name in HOURS),
            series=tuple(Series(label=name, values=tuple(row)) for (_, name), row in zip(WEEKDAYS, values, strict=True)),
        )  # fmt: skip
        facts = (Fact(value=calendar.day_name[day], label="most plays"),
                 Fact(value=f"{hour:02d}:00 to {(hour + 1) % 24:02d}:00", label="busiest hour"))  # fmt: skip
        return cards.heatmap(chart, facts=facts, **self.rest)

    def _discovery(self, cards: Any) -> Any:
        from sonara.services.insights.render.cards import Entry

        if not self.before():
            raise _Nothing("no_before")
        self.built.first = None  # what is new rests on everything played before
        played = [t for t, row in self.r.visible.tracks.items() if row.plays > 0]
        fresh = [t for t in played if t not in self.r.known_before]
        if not fresh:
            raise _Nothing("nothing_new")
        artists = sorted(self.r.new_artists, key=lambda e: (-e.plays, -e.listened_ms, str(e.id)))
        best = self.db.get(Artist, artists[0].id) if artists else None
        found = None
        if best is not None:
            self.named("lead", "artist", best.id)
            found = Entry(title=best.name, detail=f"The new artist played most: {_n(artists[0].plays, 'play')}",
                          picture=self.picture(best.artwork_id))  # fmt: skip
        return cards.discovery(tracks=len(fresh), artists=len(artists), albums=len(self.r.new_albums), found=found,
                               **self.rest)  # fmt: skip

    def _taste_profile(self, cards: Any) -> Any:
        parts = self.genre_parts()
        facts, estimated = self._traits()
        if estimated:
            self.built.basis["estimated"] = True
            self.notes.insert(0, "The tempo is an estimate from the sound.")
        return cards.taste_profile(
            genres=[(name, round(part, 4)) for name, part in parts[:6]], facts=facts, **self.rest
        )

    def _traits(self) -> tuple[list[Fact], bool]:
        """What most of the plays have in common, as far as it's known of at least half of them; whether one of it is an
        estimate."""
        from sonara.services.insights.render.cards import Fact

        rows = self.r.visible.tracks
        found = breakdowns(rows, self.facts, ("decades", "moods"))
        out = []
        for dimension, label in (("decades", "most played decade"), ("moods", "most played mood")):
            part = found[dimension]
            if (part.coverage() or 0) < MIN_KNOWN:
                continue
            names = self.catalog.labels(dimension, part.values)
            key, _, _ = part.top(1, names=names)[0]
            out.append(Fact(value=names.get(key) or key, label=label))
        tempo = means(rows, self.facts)["bpm"]
        if tempo.value is None or (tempo.coverage or 0) < MIN_KNOWN:
            return out, False
        return [*out, Fact(value=f"{round(tempo.value)} BPM", label="average tempo")], True


def _blend(db: Session, user: User, ask: CardAsk, span: periods.Span, built: Built) -> CardContent:
    """Numbers of a Blend as its participants see them (``GET /blends/{id}/statistics``), for one of them."""
    from sonara.services.blend import access, period
    from sonara.services.blend import statistics as of_blends
    from sonara.services.insights.render import cards
    from sonara.services.insights.render.values import listening

    assert ask.subject_id is not None
    try:
        blend, _ = access.get_blend(db, user, ask.subject_id)
    except NotFound:
        raise _Nothing("gone") from None
    first = max(span.first, period.day_of(blend, blend.created_at))
    if span.last < first:
        raise _Nothing("no_plays")
    start, end = replace(span, first=first).instants(blend.timezone)
    during = period.Period("days", "", "", first, span.last, start, end, False, blend.timezone)
    found = of_blends.of_blend(db, blend, user, during)
    totals, counted = found["totals"], found["counted"]
    built.first, built.last = first.isoformat(), span.last.isoformat()
    built.basis = {"plays": totals["plays"], "listened_ms": totals["listened_ms"], "imported_plays": 0,
                   "unknown_length": 0, "coverage": None, "estimated": False}  # fmt: skip
    if not totals["plays"]:
        raise _Nothing("no_plays")
    facts = [cards.Fact(value=listening(totals["listened_ms"]), label="listened")]
    for key, one in (("plays", "play"), ("recordings", "track"), ("listeners", "listener")):
        number, _, label = _n(totals[key], one).partition(" ")
        facts.append(cards.Fact(value=number, label=label))
    picture = None
    if blend.artwork_id is not None:
        picture, built.pictures = "p0", {"p0": str(blend.artwork_id)}
    notes = []
    if counted["participants"] < counted["of"]:
        notes.append(f"{counted['participants']} of {counted['of']} participants are counted.")
    return cards.blend_numbers(
        blend=blend.name, facts=facts, picture=picture, period=period_text(first, span.last), notes=notes
    )


def _achievement(ctx: Context, ask: CardAsk, built: Built, *, outside_only: bool) -> CardContent:
    from sonara.services.insights import achievements
    from sonara.services.insights.render import cards

    assert ask.subject_id is not None
    try:
        about = achievements.for_card(
            ctx.db, ctx.user, ask.subject_id, outside_only=outside_only, sc=ctx.history
        )
    except NotFound:
        raise _Nothing("gone") from None
    if about is None:
        raise _Nothing("own_only")
    # everything up to then counted; others know the month it was reached, not the day
    last = min(history.month_end(about.reached_on), ctx.today) if outside_only else about.reached_on
    built.last = last.isoformat()
    built.basis = {"plays": None, "listened_ms": None, "imported_plays": 0, "unknown_length": 0, "coverage": None,
                   "estimated": False}  # fmt: skip
    return cards.achievement(title=about.title, detail=about.detail, reached=about.reached)


# --- the answer ---------------------------------------------------------------------------------------------------------


def build(
    db: Session,
    user: User,
    ask: CardAsk,
    *,
    outside_only: bool = False,
    delay_days: int = 0,
    now: datetime | None = None,
) -> Built:
    """Count ``ask``. ``outside_only``: for people without an account (see the module); ``delay_days``: the last days aren't
    in it. A time that makes no sense raises ValidationFailed, one that takes too long QueryTooHeavy."""
    if outside_only:
        check_outside(ask)
    ctx = _context(db, user, ask, now)
    ctx.now -= timedelta(days=max(0, delay_days))
    built = Built()
    with scope.as_person(db, user):
        _ = ctx.history  # it may write (the first count of a history), so before the read-only part
        with engine.read_only(ctx):
            try:
                if ask.kind == "achievement":
                    content = _achievement(ctx, ask, built, outside_only=outside_only)
                else:
                    span = _span(ctx, ask, delay_days)
                    if ask.kind == "blend":
                        content = _blend(db, user, ask, span, built)
                    else:
                        card = _Card(ctx, ask, span, outside_only=outside_only)
                        built = card.built
                        content = card.make()
            except _Nothing as nothing:
                built.reason = nothing.reason
                return built
    built.content = content.model_dump(mode="json")
    return built


def _span(ctx: Context, ask: CardAsk, delay_days: int) -> periods.Span:
    first = ask.period.from_
    if delay_days and first is not None and ctx.today < first <= ctx.today + timedelta(days=delay_days):
        raise _Nothing("no_days")
    return engine.span_for(ctx, None, ask.period)
