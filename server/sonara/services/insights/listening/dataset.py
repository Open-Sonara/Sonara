"""The dataset ``listening``: a person's plays, by everything the library knows about the music and by when, where and how they
were played (decisions §10).

Its dimensions and filter fields are in ``facets.py``, its metrics in ``measures.py``; ``reading.py`` finds the plays a filter
means and ``counting.py`` adds them up.
"""

from __future__ import annotations

import hashlib

from sqlalchemy import text

from sonara.core.errors import ValidationFailed
from sonara.services.insights.listening import reading as readings
from sonara.services.insights.listening import sittings
from sonara.services.insights.listening.counting import Count
from sonara.services.insights.listening.facets import DIMENSIONS, FACETS, FIELDS, RULES
from sonara.services.insights.listening.measures import LIBRARY, METRICS, MORE, label
from sonara.services.insights.query import filters
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dataset, Gap, Item, Items, Plan, Table, register
from sonara.services.timemachine import spread
from sonara.services.timemachine.spread import Axis

__all__ = ["Listening", "library_version"]

# What the answers rest on besides plays: what the library says about the music, and which lists a recording is in
_CATALOG = ("tracks", "albums", "artists", "track_artists", "track_genres", "genres", "recording_version_assignments",
            "recording_relationships", "recording_artist_credits", "compositions", "composition_artists", "audio_features",
            "track_languages", "track_moods", "moods", "playlist_entries", "collection_requirements")  # fmt: skip


class Listening(Dataset):
    key = "listening"
    label = "Listening"
    description = "Your plays, by the music, by when you played it, and by where and how."
    listening = True
    evidence = "plays"
    tiebreak = "listened_ms"
    has_items = True
    metrics = METRICS
    dimensions = DIMENSIONS
    fields = FIELDS

    def check(self, ctx: Context, plan: Plan) -> None:
        grains = [d for d in plan.dimensions if FACETS[d].dimension.grain is not None]
        for key in ("consistency", "recent_plays"):
            if grains and key in plan.metrics:
                message = f"{label(key)} is about the whole period, so it can't be shown by {grains[0]}"
                raise ValidationFailed({"metrics": [message]})
        if "sessions" in plan.metrics:
            for place, names in (
                ("dimensions", plan.dimensions),
                ("filters", sorted(filters.used_fields(plan.filters))),
            ):
                wrong = next((name for name in names if name not in sittings.PER_SESSION), None)
                if wrong is not None:
                    known = ", ".join(sittings.PER_SESSION)
                    message = f"sessions can't be counted by {wrong}; they go with {known}"
                    raise ValidationFailed({place: [message]})

    def estimate(self, ctx: Context, plan: Plan) -> int:
        """About how many rows are read, from what the question needs and nothing else: this runs before every answer."""
        read = readings.of(ctx)
        needs: set[str] = set()
        for name in (*plan.dimensions, *filters.used_fields(plan.filters)):
            needs |= _needs(name)
        if any(MORE.get(key) in (*LIBRARY, "recordings", "rating") for key in plan.metrics):
            needs.add("recording")
        first, last = plan.span.first, plan.span.last
        events = read.events(first, last)
        parts = plan.filters.get("all", [plan.filters]) if plan.filters else []
        if any(p.get("field") in ("track", "album", "artist") and p.get("op") in ("eq", "in") for p in parts):
            return events // 20  # only the plays of these are read, by an index
        return spread.cost(read.sc, first, last, [Axis("", frozenset(needs))], None, None, events).rows

    def version(self, ctx: Context) -> str:
        return library_version(ctx)

    def gap(self, ctx: Context, plan: Plan) -> Gap | None:
        return Count(ctx, plan).gap if ctx.history.sealed_before is not None else None

    def run(self, ctx: Context, plan: Plan) -> Table:
        return Count(ctx, plan).table()

    def items(self, ctx: Context, plan: Plan) -> Items:
        """The recordings played, most plays first. Asked how plays ended ("what I skip"), those with the most such starts."""
        read = readings.of(ctx)
        n = read.told(
            read.narrow(plan.span.first, plan.span.last, plan.filters, library=True), [spread.RECORDING]
        )
        rows = read.recordings(n, ("plays", "events", "listened_ms", "completed", "skipped"))
        by = "events" if "outcome" in filters.used_fields(plan.filters) else "plays"
        played = sorted((-c[by], -c["listened_ms"], key) for key, c in rows.items() if c[by] > 0)
        until = plan.offset + (plan.limit if plan.limit is not None else len(played))
        page = [key for _, _, key in played[plan.offset : until]]
        titles = read.titles([key for key in page if key[:2] != "t:"])
        out = []
        for key in page:
            c, track, name = rows[key], read.track(key), titles.get(key)
            values = {"plays": c["plays"], "listened_ms": c["listened_ms"], "completed": c["completed"],
                      "skips": c["skipped"], "starts": c["events"]}  # fmt: skip
            out.append(Item(key, str(track) if track is not None else None, name.label if name else None,
                            name.detail if name else None, values=values))  # fmt: skip
        return Items(out, len(played), n.hidden, summarized=n.since is not None)


def _needs(name: str) -> frozenset[str]:
    """What has to be known of a play for a dimension or a filter."""
    if name in RULES or FACETS[name].kind in ("music", "recording"):
        return frozenset({"recording"})
    facet = FACETS[name]
    if facet.kind == "time":
        return spread.time_axis("week:monday" if facet.column == "week" else facet.column).needs
    if facet.kind == "list" or name == "outcome":
        return frozenset({"play"})
    said = {
        "device": "client_key",
        "device_group": "client_key",
        "import_source": "source_key",
        "origin": "source_key",
    }
    return frozenset({said.get(name, facet.column)})


def library_version(ctx: Context) -> str:
    """Changes when what the library or the person says about the music does, so a corrected genre shows in answers that
    are kept for days. PostgreSQL's own count of the rows written to the catalog's tables tells (a few seconds late), with
    nothing to read; the person's ratings, likes and devices are few."""
    row = ctx.db.execute(
        text("""SELECT (SELECT sum(n_tup_ins + n_tup_upd + n_tup_del) FROM pg_stat_user_tables
    WHERE schemaname = current_schema() AND relname = ANY(:tables)),
  (SELECT concat_ws(':', count(*), max(updated_at)) FROM user_ratings WHERE user_id = :u),
  (SELECT concat_ws(':', count(*), max(created_at)) FROM favorites WHERE user_id = :u),
  (SELECT string_agg(concat_ws(':', id, name, group_name), ',' ORDER BY id) FROM devices WHERE user_id = :u)"""),
        {"u": ctx.user_id, "tables": list(_CATALOG)},
    ).one()
    return hashlib.sha256("|".join(str(v) for v in row).encode()).hexdigest()[:16]


register(Listening())
