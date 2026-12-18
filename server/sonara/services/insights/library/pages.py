"""What the library's pages show: the stored or counted numbers with their names, what each rests on, and where it leads.

A **figure** is one number that explains itself: its unit, its basis, what it is part of (``of``), how much is known
(``coverage``), the term that defines it, the check whose list has its tracks (``check``), the page of Sonara that deals
with it (``page``, only when the person may open it). ``value`` None means not known, never 0; ``note`` then says why.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from sonara.core import cache
from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.services.insights import config, scope
from sonara.services.insights.library import (
    checks,
    formats,
    health,
    items,
    plays,
    quality,
    repairs,
    snapshots,
    twins,
    utilization,
)
from sonara.services.insights.library.checks import Check, Reader
from sonara.services.insights.library.formats import FORMATS
from sonara.services.insights.library.snapshots import Section
from sonara.services.insights.query import filters
from sonara.services.insights.query.context import Context

__all__ = [
    "check_items",
    "duplicates",
    "health_page",
    "quality_page",
    "statistics_page",
    "utilization_page",
    "utilization_server",
]

HISTORY_DAYS = 365
OWN_TTL_S = 600
PENDING_TTL_S = 20  # Time Machine is still at work on its lists
NOT_THERE = {
    "counting": "The library is being counted. The numbers are there in a few minutes.",
    "too_large": "This takes too long to count for your part of the library.",
}
MANAGE, EDIT = "library.manage", "metadata.edit"


def _state(section: Section) -> dict[str, Any]:
    return {
        "state": section.state, "computed_at": section.computed_at, "live": section.live,
        "counting": section.counting, "percent": section.percent,
        "message": None if section.data is not None else NOT_THERE[section.state],
    }  # fmt: skip


def _figure(
    key: str, label: str, value: float | int | None, unit: str = "count", *, basis: str = "measured",
    definition: str | None = None, of: int | None = None, coverage: tuple[int, int, str] | None = None,
    check: str | None = None, page: str | None = None, note: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    return {
        "key": key, "label": label, "value": value, "unit": unit, "basis": basis, "definition": definition, "of": of,
        "coverage": None if coverage is None else {
            "key": key, "known": coverage[0], "total": coverage[1], "of": coverage[2], "since": None},
        "check": check, "page": page, "note": note,
    }  # fmt: skip


def _page(ctx: Context, path: str, permission: str) -> str | None:
    return path if ctx.has(permission) else None


# --- what the library holds -------------------------------------------------------------------------------------------


def statistics_page(ctx: Context) -> dict[str, Any]:
    section = snapshots.read(ctx, "statistics")
    missing = _missing_recordings(ctx)
    found = section.data
    return {**_state(section), "figures": [] if found is None else [*_statistics(ctx, found), missing]}


def _missing_recordings(ctx: Context) -> dict[str, Any]:
    """Recordings the person's collections want and the library doesn't have: theirs, so it is read now."""
    label, page = "Missing recordings", "/collections/missing"
    if not ctx.has("collections.use"):
        return _figure("missing_recordings", label, None, note="Collections aren't available to you.")
    from sonara.services.collections import missing

    return _figure("missing_recordings", label, missing.counts(ctx.db, ctx.user)["open"], page=page,
                   note="Recordings your collections want that aren't in the library.")  # fmt: skip


def _length(found: Mapping[str, Any]) -> dict[str, Any]:
    """Tracks whose length isn't known are missing in the sum, so it says how many it is about."""
    tracks, timed = found["tracks"], found["timed"]
    known = timed or not tracks
    return _figure("duration_ms", "Length", found["duration_ms"] if known else None, "ms", coverage=(timed, tracks, "tracks"),
                   basis="measured" if timed == tracks else "incomplete",
                   note=None if known else "The length of no track is known.")  # fmt: skip


def _statistics(ctx: Context, found: Mapping[str, Any]) -> list[dict[str, Any]]:
    tracks, works, files, added = found["tracks"], found["works"], found["files"], found["added"]
    albums, twice = found["album_completeness"], found["duplicate_groups"]
    whole = "This is only counted for the whole library."
    duplicates_page = _page(ctx, "/library/duplicates", MANAGE)
    return [
        _figure("tracks", "Tracks", tracks, definition="library_tracks"),
        _figure("different_recordings", "Different recordings", found["different"], definition="different_recordings",
                basis="measured" if found["fingerprinted"] == tracks else "incomplete",
                coverage=(found["fingerprinted"], tracks, "tracks")),
        _figure("works", "Songs", works["count"], definition="works",
                basis="measured" if not works["without"] else "incomplete", coverage=(works["tracks"], tracks, "tracks")),
        _figure("artists", "Artists", found["artists"]),
        _figure("albums", "Albums", found["albums"]),
        _figure("genres", "Genres", found["genres"]),
        _length(found),
        _figure("size", "Size", files["bytes"], "bytes", definition="library_size"),
        _figure("files", "Files", files["count"]),
        _figure("compilation_parts", "Parts of compilations", found["compilation_parts"], of=tracks,
                note="Tracks that are a stretch of another track's file, so they have no file of their own."),
        *(_figure(f"added_{days}", f"Added in the last {days} days", n, of=tracks, definition="still_here",
                  check="recently_added" if days == str(checks.RECENT_DAYS) else None) for days, n in added.items()),
        _figure("missing_files", "Missing files", files["missing"], check="missing_files"),
        _figure("unreadable_files", "Unreadable files", files["unreadable"], check="unreadable_files"),
        _figure("incomplete_albums", "Incomplete albums", albums and albums["incomplete"], page="/collections/albums",
                coverage=albums and (albums["complete"] + albums["incomplete"],
                                     albums["complete"] + albums["incomplete"] + albums["unknown"] + albums["pending"],
                                     "albums"),
                basis="incomplete" if albums and albums["unknown"] + albums["pending"] else "measured",
                note=None if albums else whole),
        _figure("duplicate_files", "Groups of duplicate files", twice and twice["files"], check="duplicate_files",
                page=duplicates_page, note=None if twice else whole),
        _figure("possible_duplicates", "Groups of possible duplicates", twice and twice["possible"], basis="estimated",
                check="possible_duplicates", page=duplicates_page, note=None if twice else whole),
    ]  # fmt: skip


# --- metadata health ---------------------------------------------------------------------------------------------------


def health_page(ctx: Context, *, days: int = 90) -> dict[str, Any]:
    section = snapshots.read(ctx, "health")
    found = section.data
    shown = [c for c in checks.library_checks() if c.group not in ("library", "quality")]
    offered = _offered(ctx, shown)
    mine = {r["key"] for r in offered}
    page: dict[str, Any] = {
        **_state(section), "score": None, "tracks": None, "complete": None, "parts": [], "groups": [], "history": [],
        "repairs": offered, "same_artists": None, "same_albums": None,
        "drop_points": config.settings(ctx.db).completeness_drop_points,
    }  # fmt: skip
    if found is None:
        return page
    page.update({k: found[k] for k in ("score", "tracks", "complete", "same_artists", "same_albums")})
    page["parts"] = [_part(p) for p in found["parts"]]
    page["groups"] = [
        {"key": group, "label": checks.GROUPS[group],
         "checks": [{**_named(c), "found": found["checks"][c.key], "repairs": [r for r in c.repairs if r in mine]}
                    for c in shown if c.group == group]}
        for group in dict.fromkeys(c.group for c in shown)
    ]  # fmt: skip
    if not section.live:
        today = utcnow().date()
        now = snapshots.alike(found)
        page["history"] = [
            {**{k: day[k] for k in ("day", "score", "tracks", "complete")}, "comparable": day["alike"] == now}
            for day in snapshots.history(ctx.db, today - timedelta(days=days), today)
        ]
    return page


def _named(check: Check) -> dict[str, Any]:
    return {"key": check.key, "label": check.label, "sentence": check.sentence, "group": check.group}


def _part(part: Mapping[str, Any]) -> dict[str, Any]:
    """A line of "how the score is calculated"."""
    of, settled = part["of"], part["settled"]
    reason = None if part["counted"] else health.LEFT_OUT[part["key"]][1]
    return {"key": part["key"], "label": checks.get(part["key"]).part, "weight": part["weight"], "counted": part["counted"],
            "reason": reason, "settled": settled, "of": of, "missing": of - settled,
            "share": round(100 * settled / of, 1) if of else None}  # fmt: skip


def _offered(ctx: Context, of: Iterable[Check]) -> list[dict[str, Any]]:
    """What this person may start about what these checks find (an API key starts nothing)."""
    if ctx.via_key:
        return []
    wanted = {r for c in of for r in c.repairs}
    return [_repair(r, available) for r, available in repairs.offered(ctx.db, ctx.user) if r.key in wanted]


def _repair(repair: repairs.Repair, available: bool) -> dict[str, Any]:
    return {"key": repair.key, "label": repair.label, "sentence": repair.sentence, "kind": repair.kind,
            "path": repair.path, "body": repair.body, "max_tracks": repair.max_tracks, "available": available}  # fmt: skip


# --- audio quality ------------------------------------------------------------------------------------------------------


# a header that doesn't say which it is gets a line only when there is one
_KINDS = (
    ("lossless", "Lossless formats", "yes"),
    ("lossy", "Lossy formats", "no"),
    ("unknown", "Format not known", None),
)


def quality_page(ctx: Context) -> dict[str, Any]:
    section = snapshots.read(ctx, "quality")
    found = section.data
    page: dict[str, Any] = {
        **_state(section), "figures": [], "recordings": None, "files": None, "authenticity": [], "compliance": [],
        "tiers": [], "analysis": None,
        "repairs": _offered(ctx, (c for c in checks.library_checks() if c.group == "quality")),
    }  # fmt: skip
    if found is None:
        return page
    tracks, analysis = sum(found["compliance"].values()), found["analysis"]
    page["figures"] = [_of_quality(check, n, found, tracks) for check, n in found["checks"].items()]
    for counted, dataset in (("recordings", "library"), ("files", "files")):
        of = found[counted]
        page[counted] = {
            "count": of["count"], "bytes": of["bytes"], "duration_ms": of["duration_ms"],
            "distributions": [_distribution(key, rows, of["count"], dataset) for key, rows in of["by"].items()],
        }  # fmt: skip
    page["authenticity"] = [
        {"kind": kind, "label": label, "count": sum(found["authenticity"][kind].values()),
         "rows": _named_rows(quality.VERDICT_NAMES, found["authenticity"][kind], "authenticity",
                             also=_leaf("lossless", format_id))}
        for kind, label, format_id in _KINDS if format_id or any(found["authenticity"][kind].values())
    ]  # fmt: skip
    page["compliance"] = _named_rows(quality.COMPLIANCE_NAMES, found["compliance"], "compliance")
    page["tiers"] = _named_rows(quality.TIER_NAMES, found["tiers"], "tier")
    page["analysis"] = {**analysis, "tracks": tracks}
    return page


def _of_quality(key: str, n: int, found: Mapping[str, Any], tracks: int) -> dict[str, Any]:
    """What isn't known is said beside the number: without a profile or an analysis nothing can be found."""
    check = checks.get(key)
    profiled, analyzed = found["with_profile"], found["analysis"]["analyzed"]
    if key in ("below_quality", "temporary_quality"):
        if not profiled:
            return _figure(key, check.label, None, definition="below_quality" if key == "below_quality" else None,
                           coverage=(0, tracks, "tracks"), note="No track has a quality profile that says what is wanted.")  # fmt: skip
        return _figure(key, check.label, n, of=tracks, check=key, coverage=(profiled, tracks, "tracks"),
                       definition="below_quality" if key == "below_quality" else None,
                       basis="measured" if profiled == tracks else "incomplete")  # fmt: skip
    if key == "suspected_conversion":
        counted = sum(
            n for verdict, n in found["authenticity"]["lossless"].items() if verdict != "not_analyzed"
        )
        every = sum(found["authenticity"]["lossless"].values())
        return _figure(key, check.label, n if counted or not every else None, basis="estimated", of=every, check=key,
                       definition="authenticity", coverage=(counted, every, "tracks"),
                       note=None if analyzed else "No file has been analyzed in depth yet.")  # fmt: skip
    return _figure(key, check.label, n, of=tracks, check=key)


def _distribution(key: str, rows: Sequence[Mapping[str, Any]], total: int, dataset: str) -> dict[str, Any]:
    field = "file_size" if key == "size" else key
    return {
        "key": key, "label": FORMATS[key].label, "ordered": FORMATS[key].steps,
        "rows": [{**row, "label": formats.name(key, row["id"]), "share": round(100 * row["count"] / total, 1),
                  "request": None if row["id"] == "other" else _request(dataset, _leaf(field, row["id"]))} for row in rows],
    }  # fmt: skip


def _named_rows(
    names: Mapping[str, str], counts: Mapping[str, int], field: str, *, also: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    total = sum(counts.values())
    return [{"id": key, "label": label, "count": counts.get(key, 0),
             "share": round(100 * counts.get(key, 0) / total, 1) if total else None,
             "request": _request("library", filters.both(also, _leaf(field, key)))} for key, label in names.items()]  # fmt: skip


def _leaf(field: str, value: str | None) -> dict[str, Any]:
    return {"field": field, "op": "empty"} if value is None else {"field": field, "op": "eq", "value": value}


def _request(dataset: str, node: dict[str, Any] | None) -> dict[str, Any]:
    """What ``POST /insights/items``, an export or a playlist takes to get at the tracks."""
    return {"dataset": dataset, "filters": node}


# --- how much of it is used ---------------------------------------------------------------------------------------------


def utilization_page(ctx: Context) -> dict[str, Any]:
    """The person's own use. Kept for ten minutes, or until they play something."""
    reader = Reader(ctx.db, ctx.user, now=ctx.now)
    key = cache.key("insights.utilization", ctx.user_id, scope.restriction_signature(ctx.user), snapshots.generation(),
                    plays.version(ctx.db, ctx.user), reader.forgotten_known, ctx.user.history_enabled, ctx.via_key,
                    ctx.today)  # fmt: skip
    if (kept := cache.get(key)) is not None:
        return dict(kept)
    with scope.as_person(ctx.db, ctx.user):
        elsewhere = utilization.elsewhere(ctx.db, ctx.user, api_key=ctx.via_key)
        first = ctx.first_day
        with snapshots.alone(ctx):
            found = utilization.own(reader)
    page = {
        "computed_at": utc_iso(ctx.now), "recording": bool(ctx.user.history_enabled),
        "known_since": first.isoformat() if first is not None else None,
        "figures": [*_use(found), *_own_only(found)],
        "downloads": _conversion(found["downloads"]),
        "missing": elsewhere["missing"],
        "forgotten": None if found["forgotten_favorites"] is None else {
            "tracks": found["forgotten_favorites"], "pending": bool(elsewhere["forgotten_pending"])},
        "suggestions": [{**_named(checks.get(s["key"])), "tracks": s["tracks"],
                         "request": _request("usage", _leaf("check", s["key"]))} for s in found["suggestions"]],
    }  # fmt: skip
    pending = (elsewhere["missing"] or {}).get("pending") or elsewhere["forgotten_pending"]
    cache.put(key, page, PENDING_TTL_S if pending else OWN_TTL_S)
    return page


_TOO_FEW = f"Fewer than {utilization.FEWEST} of them: a number could tell what one person plays."
_ROUNDED = "Rounded to steps of 5 %, so that they don't tell what one person plays."


def _use(found: Mapping[str, Any], *, own: bool = True) -> list[dict[str, Any]]:
    """``own`` false: what anybody plays, where nothing opens a list."""
    tracks, albums, artists, large = (found[k] for k in ("tracks", "albums", "artists", "large_files"))
    total = tracks["total"]

    basis = "measured" if own else "estimated"  # what anybody plays is rounded

    def figure(
        key: str, label: str, value: int | None, of: int, check: str | None = None, **more: Any
    ) -> dict[str, Any]:
        term = more.pop("definition", None)
        if value is None:
            more["note"] = _TOO_FEW
        return _figure(key, label, value, of=of, check=check if own else None, basis=basis,
                       definition=term if own else "used_by_anybody", **more)  # fmt: skip

    days = checks.NEW_DAYS
    return [
        figure("played", "Played tracks", tracks["played"], total,
               definition="library_played"),
        figure("never_played", "Never played", tracks["never_played"], total, "never_played"),
        figure("albums_opened", "Albums opened", albums["opened"], albums["total"], definition="albums_opened"),
        figure("albums_in_full", "Albums heard in full", albums["in_full"], albums["total"]),
        figure("artists_never_heard", "Artists never heard",
               None if artists["heard"] is None else artists["total"] - artists["heard"], artists["total"],
               "artists_never_played", definition="artists_heard"),
        figure("new_never_played", f"Added in the last {days} days, never played", tracks["new_never_played"],
               tracks["new"], "new_never_played"),
        figure("frequently_played", "Played often", tracks["frequently_played"], total, "frequently_played",
               note=f"At least {checks.FREQUENT_PLAYS} plays."),
        figure("rarely_played", "Rarely played", tracks["rarely_played"], total, "rarely_played",
               note=f"Once or twice, and here for more than {days} days."),
        figure("large_rarely_played", "Large files rarely played", large["rarely_played"], large["total"],
               "large_rarely_played", note=f"At least {checks.LARGE_BYTES // 1024**2} MB, played twice at most, and here "
               f"for more than {days} days."),
        _figure("large_rarely_played_bytes", "Size of these files", large["bytes"], "bytes", basis=basis,
                check="large_rarely_played" if own else None, note=None if large["bytes"] is not None else _TOO_FEW),
        _figure("played_duration_ms", "Length of what is played", found["duration_ms"]["played"], "ms", basis=basis,
                of=found["duration_ms"]["total"], note=None if found["duration_ms"]["played"] is not None else _TOO_FEW),
    ]  # fmt: skip


def _own_only(found: Mapping[str, Any]) -> list[dict[str, Any]]:
    tracks = found["tracks"]
    return [
        _figure("played_lately", "Played in the last 12 months", tracks["played_lately"], of=tracks["total"]),
        _figure("not_played_lately", "Not played for a year", tracks["not_played_lately"], of=tracks["total"],
                check="not_played_lately"),
        _figure("got_never_played", "Downloaded for you, never played",
                found["downloads"]["total"] - found["downloads"]["played"], of=found["downloads"]["total"],
                check="got_never_played"),
    ]  # fmt: skip


def _conversion(found: Mapping[str, Any]) -> dict[str, Any]:
    """Shares only where there are downloads old enough to say."""
    return {
        "total": found["total"], "played": found["played"], "median_wait_s": found["median_wait_s"],
        "definition": "conversion",
        "within": [{**w, "share": round(100 * w["played"] / w["of"], 1) if w["of"] and w["played"] is not None else None}
                   for w in found["within"]],
    }  # fmt: skip


def utilization_server(ctx: Context) -> dict[str, Any]:
    """What anybody plays, as it was counted for holders of ``library.manage``: numbers only."""
    section = snapshots.read(ctx, "utilization")
    found = section.data or {}
    enough = bool(found.get("enough"))
    least = utilization.MIN_PEOPLE
    message = f"Fewer than {least} people have plays that may be counted, so there are no numbers: they would say what one of them plays."
    page = _state(section)
    return {
        **page, "enough": enough, "people": found.get("people"), "minimum_people": least,
        "message": page["message"] or (None if enough else message),
        "figures": _use(found, own=False) if enough else [],
        "rounding": _ROUNDED if enough else None,
        "downloads": {**_conversion(found["downloads"]), "definition": "used_by_anybody"}
        if enough and found["downloads"] else None,
    }  # fmt: skip


# --- the lists ------------------------------------------------------------------------------------------------------------


def check_items(
    ctx: Context, key: str, *, narrowed: Mapping[str, Any], sort: str | None, limit: int, offset: int
) -> tuple[dict[str, Any], items.Page]:
    """What a check finds, as this person sees it. ``narrowed``: ``{field: id}`` of one artist, album, genre, folder."""
    check = checks.get(key)
    ctx.require(check.permission, check.label)
    node = filters.both(*(_leaf(field, str(value)) for field, value in narrowed.items() if value is not None))
    with scope.as_person(ctx.db, ctx.user), snapshots.alone(ctx):
        found = items.page(
            Reader(ctx.db, ctx.user, now=ctx.now), check, filters=node, sort=sort, limit=limit, offset=offset
        )
    field = "quality_check" if check.permission == "quality.use" else "check"
    after = offset + limit
    head = {
        "check": _named(check), "sort": sort or check.sort, "sorts": [{"id": k, "label": v} for k, v in items.SORTS.items()],
        "total": found.total, "next_offset": after if found.total > after else None,
        "request": _request("usage", filters.both(_leaf(field, key), node)) if check.only_playable else None,
        "repairs": _offered(ctx, (check,)),
    }  # fmt: skip
    return head, found


def duplicates(ctx: Context, kind: str, *, limit: int, offset: int) -> dict[str, Any]:
    """Artists or albums that may be one."""
    if kind not in ("artists", "albums"):
        raise ValidationFailed({"kind": ["artists or albums"]})
    with scope.as_person(ctx.db, ctx.user), snapshots.alone(ctx):
        groups = twins.artists(ctx.db) if kind == "artists" else twins.albums(ctx.db)
        shown = twins.described(
            ctx.db, "artists" if kind == "artists" else "albums", groups[offset : offset + limit]
        )
    after = offset + limit
    return {
        "kind": kind, "total": len(groups), "next_offset": after if len(groups) > after else None,
        "groups": [{"reason": g.reason, "reason_label": twins.REASONS[g.reason], "different_ids": g.different_ids,
                    "entries": g.entries} for g in shown],
    }  # fmt: skip
