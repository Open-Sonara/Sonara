"""What the datasets ``listening`` and ``sessions`` answer on a small history counted by hand: totals, "Other", another period,
what isn't known, restrictions, lists a play was started from, refusals, and what other people may see of it."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import Playlist, PlaylistEntry, User
from sonara.services.insights import outside, widgets
from sonara.services.insights.listening.facets import RULES
from sonara.services.insights.query import InsightsQuery, ItemsRequest, Period, datasets
from sonara.services.insights.query import engine as engine_module
from sonara.services.insights.scope import as_person
from tests import insights_helpers as h
from tests import insights_sharing_helpers as sharing
from tests.insights_helpers import NOW, Library, Listen, rows, totals

pytestmark = pytest.mark.integration

MARCH = (date(2026, 3, 1), date(2026, 3, 17))
MINUTE = 60_000


def at(month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def music(db: Session) -> Library:
    return h.small_library(db)


@pytest.fixture
def ana(db: Session, music: Library) -> User:
    """From 1 to 17 March: 8 plays and one skip.

    ======== ===== ========= ====== =========================================================
    Alpha 1  8:00  2, 3, 4    3 min  of 3:20, so to the end; on the kitchen device, from a mix
    Alpha 1  5 March                 imported: how long isn't known, nor when that day
    Alpha 2  8:05  2          2 min  of 3:40
    Alpha 2  21:00 10         2 min
    Beta 3   21:05 10         4 min  of 4:00, a remix
    Gamma 1  21:10 10         5 s    skipped
    Delta 1  21:11 10         3 min  of 3:20, with Alpha as a guest; rock and electronic
    ======== ===== ========= ====== =========================================================

    In February: Alpha 1 and Gamma 1 once each, 3 minutes."""
    user = h.make_user(db, "ana")
    kitchen = h.make_device(db, user, "Kitchen")
    here = {"device_id": kitchen.id, "source_kind": "mix", "source_ref": "daily"}
    h.listen(
        db, user,
        *(Listen(music["Alpha 1"], at(3, day, 8), more=here) for day in (2, 3, 4)),
        Listen(music["Alpha 1"], date(2026, 3, 5), None, source=h.make_source(db, user)),
        Listen(music["Alpha 2"], at(3, 2, 8, 5), 2 * MINUTE),
        Listen(music["Alpha 2"], at(3, 10, 21), 2 * MINUTE),
        Listen(music["Beta 3"], at(3, 10, 21, 5), 4 * MINUTE),
        Listen(music["Gamma 1"], at(3, 10, 21, 10), 5_000),
        Listen(music["Delta 1"], at(3, 10, 21, 11)),
        Listen(music["Alpha 1"], at(2, 10)),
        Listen(music["Gamma 1"], at(2, 11)),
    )  # fmt: skip
    return user


def ask(db: Session, user: User, metrics: list[str], by: list[str] | None = None, *, dataset: str = "listening",
        period: Any = MARCH, **query: Any) -> dict[str, Any]:  # fmt: skip
    return h.ask(db, user, metrics, by or [], dataset=dataset, period=period, **query)


def covered(answer: dict[str, Any], key: str) -> tuple[int, int, str]:
    found = next(c for c in answer["coverage"] if c["key"] == key)
    return found["known"], found["total"], found["of"]


def named(answer: dict[str, Any], metric: str) -> dict[str, Any]:
    """``{label: value}``"""
    return {next(iter(r["keys"].values()))["label"]: r["values"][metric]["value"] for r in answer["rows"]}


# --- numbers ------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rolled_up", [False, True])
def test_the_numbers_of_a_period(db: Session, ana: User, rolled_up: bool) -> None:
    if rolled_up:
        h.rebuild_now(db, ana, now=NOW)
    many = ask(db, ana, ["plays", "starts", "completed", "partial", "skips", "listened_ms"])
    assert totals(many) == {"plays": 8, "starts": 9, "completed": 5, "partial": 2, "skips": 1,
                            "listened_ms": (3 * 3 + 2 * 2 + 4 + 3) * MINUTE + 5_000}  # fmt: skip
    assert covered(many, "listened_ms") == (8, 9, "starts")  # the import doesn't say
    rates = ask(
        db, ana, ["completion_rate", "skip_rate", "replay_rate", "unique_tracks", "active_days", "sessions"]
    )
    got = totals(rates)
    assert got["completion_rate"] == pytest.approx(
        100 * 5 / 7, abs=0.1
    )  # 100 % is every play whose end is known
    assert got["skip_rate"] == pytest.approx(100 / 8, abs=0.1)  # ... every start whose end is known
    assert got["replay_rate"] == pytest.approx(100 * 4 / 8, abs=0.1)
    assert (got["unique_tracks"], got["active_days"]) == (4, 5)
    assert (
        got["sessions"] == 5
    )  # three mornings in the kitchen, one elsewhere, one evening; a day without a time is in none
    days = ask(db, ana, ["average_per_day", "average_per_active_day", "plays_per_active_day"])
    time = (3 * 3 + 2 * 2 + 4 + 3) * MINUTE + 5_000
    assert totals(days) == {"average_per_day": pytest.approx(time / 17, abs=1), "plays_per_active_day": 1.6,
                            "average_per_active_day": pytest.approx(time / 5, abs=1)}  # fmt: skip


def test_groups_that_overlap_and_groups_that_do_not(db: Session, ana: User, music: Library) -> None:
    artists = ask(db, ana, ["plays"], ["artist"])
    assert named(artists, "plays") == {"Alpha": 7, "Beta": 1, "Delta": 1}  # Delta 1 counts for its guest, too
    assert (
        totals(artists) == {"plays": 8}
        and not next(c for c in artists["columns"] if c["key"] == "artist")["additive"]
    )
    genres = ask(db, ana, ["plays"], ["genre"])
    assert named(genres, "plays") == {"Test rock": 7, "Test electronic": 2}
    tracks = ask(db, ana, ["plays"], ["track"], limit=2, other=True)
    assert rows(tracks, "plays") == {str(music["Alpha 1"].id): 4, str(music["Alpha 2"].id): 2}
    assert tracks["total_rows"] == 4 and tracks["other"][0]["values"]["plays"]["value"] == 2
    guests = ask(db, ana, ["plays"], ["featured_artist"])
    assert named(guests, "plays") == {"Alpha": 1}


def test_beside_the_period_before(db: Session, ana: User, music: Library) -> None:
    month = {"from": "2026-03-01", "to": "2026-03-17"}
    found = ask(
        db, ana, ["plays"], ["track"], period=month, compare={"from": "2026-02-01", "to": "2026-02-17"}
    )
    assert rows(found, "plays", "previous") == {
        str(music["Alpha 1"].id): 1, str(music["Alpha 2"].id): 0, str(music["Beta 3"].id): 0, str(music["Delta 1"].id): 0,
    }  # fmt: skip
    assert found["totals"]["plays"] == {
        "value": 8,
        "previous": 2,
        "change": 6,
        "percent": None,
        "new": False,
    }  # 2 is no base


# --- what isn't known -----------------------------------------------------------------------------------------------------------


def test_what_is_not_known_is_said(db: Session, ana: User) -> None:
    decades = ask(db, ana, ["plays"], ["decade"])
    assert named(decades, "plays") == {"1990s": 6, "2010s": 1, "2020s": 1}
    february = ask(db, ana, ["plays"], ["decade"], period=(date(2026, 2, 1), date(2026, 2, 28)))
    assert None in rows(february, "plays") and covered(february, "decade") == (1, 2, "plays")
    hours = ask(db, ana, ["plays"], ["hour"])
    assert rows(hours, "plays")["8"] == 4 and rows(hours, "plays")["21"] == 3
    assert covered(hours, "hour") == (7, 8, "plays")  # the imported day has no hour
    started = ask(db, ana, ["plays"], ["source_kind"])
    assert rows(started, "plays")["mix"] == 3 and covered(started, "source_kind") == (3, 8, "plays")
    assert next(c for c in started["coverage"] if c["key"] == "source_kind")["since"] == "2026-03-02"
    real = ask(db, ana, ["wall_ms", "equivalent_plays"])
    assert totals(real) == {"wall_ms": None, "equivalent_plays": None}  # never recorded, so not 0
    tempo = ask(db, ana, ["plays"], ["bpm"])
    assert sum(v for k, v in rows(tempo, "plays").items() if k is not None) == 8


def test_how_plays_ended_and_the_tracks_behind(db: Session, ana: User, music: Library) -> None:
    ended = ask(db, ana, ["starts"], ["outcome"])
    assert rows(ended, "starts") == {"completed": 5, "partial": 2, "skipped": 1, None: 1}
    period = Period(from_=MARCH[0], to=MARCH[1])
    skipped = h.tracks_behind(db, ana, ItemsRequest(dataset="listening", period=period,
                              filters={"field": "outcome", "op": "eq", "value": "skipped"}))  # fmt: skip
    assert [i["track_id"] for i in skipped["items"]] == [str(music["Gamma 1"].id)]
    assert skipped["items"][0]["values"]["starts"] == 1
    rock = h.tracks_behind(db, ana, ItemsRequest(dataset="listening", period=period,
                           filters={"field": "genre", "op": "eq", "value": str(music.genres["rock"].id)}))  # fmt: skip
    assert [i["track_id"] for i in rock["items"]] == [
        str(music[t].id) for t in ("Alpha 1", "Alpha 2", "Delta 1")
    ]


def test_filters_about_the_track_and_the_play(db: Session, ana: User, music: Library) -> None:
    h.like(db, ana, music["Alpha 2"])

    def plays(*conditions: dict[str, Any], of: str = "all") -> Any:
        return totals(ask(db, ana, ["plays"], filters={of: list(conditions)}))["plays"]

    remix = {"field": "version_type", "op": "eq", "value": "remix"}
    rock = {"field": "genre", "op": "eq", "value": str(music.genres["rock"].id)}
    evening = {"field": "hour", "op": "in", "value": ["21"]}
    assert (plays(remix), plays(rock), plays(evening)) == (1, 7, 3)
    assert plays(rock, evening) == 2 and plays(remix, rock, of="any") == 8
    assert plays({"not": rock}) == 1
    assert plays({"field": "liked", "op": "eq", "value": True}) == 2
    assert plays({"field": "exact_bpm", "op": "between", "value": [100, 125]}) == 6
    assert plays({"field": "duration_ms", "op": "gte", "value": 220_000}) == 3
    assert plays({"field": "released", "op": "lt", "value": 2000}) == 6
    assert plays({"field": "origin", "op": "eq", "value": "imported"}) == 1
    assert plays({"field": "title", "op": "contains", "value": "alpha"}) == 6


def test_every_field_about_the_track_with_every_operator(db: Session, ana: User, music: Library) -> None:
    """It has an answer, or the question is refused for its operator or value. What is known and what isn't are everything."""
    ds = datasets.get("listening")
    assert ds is not None
    fields = ds.filter_fields()
    value: dict[str, Any] = {
        "number": 5,
        "bool": True,
        "text": "a",
        "choice": "flac",
        "entity": str(uuid.uuid4()),
    }
    answered = 0
    for key in RULES:
        one = value[fields[key].kind]
        for op in (
            "eq",
            "ne",
            "gt",
            "gte",
            "lt",
            "lte",
            "contains",
            "not_contains",
            "in",
            "not_in",
            "between",
        ):
            node = {"field": key, "op": op, "value": [one, one] if op in ("in", "not_in", "between") else one}
            refused, plays = None, 0
            try:
                plays = totals(ask(db, ana, ["plays"], filters=node))["plays"]
            except ValidationFailed as why:
                refused = str(why.details)
            assert refused is None or refused.count("filters.") == 1, (node, refused)
            assert 0 <= plays <= 8, node
            answered += refused is None
        try:
            halves = [
                totals(ask(db, ana, ["plays"], filters={"field": key, "op": op}))["plays"]
                for op in ("empty", "not_empty")
            ]
        except ValidationFailed:
            continue  # yes or no, and nothing between
        assert sum(halves) == 8, key
    assert answered > 50


def test_playlists_count_what_is_still_in_them(db: Session, ana: User, music: Library) -> None:
    """A play counts for the list it was started from while the track is in it. Somebody else's private list isn't named."""
    bob = h.make_user(db, "bob")
    mine, theirs = (
        Playlist(owner_id=u.id, name=n, position="a0") for u, n in ((ana, "Morning"), (bob, "Not yours"))
    )
    db.add_all([mine, theirs])
    db.flush()
    db.add_all(
        PlaylistEntry(playlist_id=p.id, track_id=music["Alpha 1"].id, position="a0") for p in (mine, theirs)
    )
    db.commit()

    def started(track: str, playlist: Playlist, minute: int) -> Listen:
        more = {"context_type": "playlist", "context_id": playlist.id}
        return Listen(music[track], at(3, 12, 9, minute), more=more)

    h.listen(db, ana, started("Alpha 1", mine, 0), started("Alpha 1", mine, 4), started("Alpha 2", mine, 8),
             started("Alpha 1", theirs, 12))  # fmt: skip
    found = ask(db, ana, ["plays"], ["playlist"])
    assert named(found, "plays").get("Morning") == 2 and "Not yours" not in json.dumps(found, default=str)
    kinds = ask(db, ana, ["plays"], ["context_type"])
    assert rows(kinds, "plays")["playlist"] == 4


def test_devices(db: Session, ana: User) -> None:
    found = ask(db, ana, ["plays"], ["device"])
    assert named(found, "plays")["Kitchen"] == 3
    everything = ask(db, ana, ["plays"], ["client"])
    assert sum(rows(everything, "plays").values()) == 8


# --- sessions -----------------------------------------------------------------------------------------------------------------


def test_sessions_by_their_start(db: Session, ana: User) -> None:
    found = ask(db, ana, ["sessions", "plays", "average_length_ms", "longest_ms"], dataset="sessions")
    evening = (11 + 3) * MINUTE  # from 21:00 to the end of Delta 1 at 21:14
    mornings = (3 * 3 + 2) * MINUTE  # 2 March is two: the kitchen's and the one without a device
    assert totals(found) == {"sessions": 5, "plays": 7, "longest_ms": evening,
                             "average_length_ms": pytest.approx((evening + mornings) / 5, abs=1)}  # fmt: skip
    hours = ask(db, ana, ["sessions"], ["hour"], dataset="sessions")
    assert {k: v for k, v in rows(hours, "sessions").items() if v} == {"8": 4, "21": 1}
    kitchen = ask(db, ana, ["sessions"], ["device"], dataset="sessions")
    assert named(kitchen, "sessions")["Kitchen"] == 3


# --- who is asking --------------------------------------------------------------------------------------------------------------


def test_nobody_else_is_counted(db: Session, ana: User, music: Library) -> None:
    before = {
        by: ask(db, ana, ["plays", "listened_ms"], [by])["rows"]
        for by in ("track", "artist", "day", "client")
    }
    bob = h.make_user(db, "bob", role="admin")
    h.listen(db, bob, *(Listen(t, at(3, 2, 8, n)) for n, t in enumerate(music.tracks.values())))
    assert {by: ask(db, ana, ["plays", "listened_ms"], [by])["rows"] for by in before} == before
    assert totals(ask(db, bob, ["plays"])) == {"plays": 12}


def test_somebody_who_never_played_anything(db: Session, music: Library) -> None:
    carl = h.make_user(db, "carl")
    found = ask(db, carl, ["plays", "listened_ms", "completion_rate", "unique_tracks"])
    assert set(totals(found).values()) == {None} and [w["code"] for w in found["warnings"]] == [
        "before_history"
    ]
    for by in ("artist", "source_kind", "outcome", "playlist"):
        assert ask(db, carl, ["plays"], [by])["rows"] == []
    assert h.tracks_behind(db, carl, ItemsRequest(dataset="listening"))["items"] == []
    assert (
        totals(ask(db, carl, ["sessions", "average_length_ms"], dataset="sessions"))["average_length_ms"]
        is None
    )


def test_what_the_account_may_not_see_is_in_the_sums_and_not_named(db: Session, music: Library) -> None:
    eve = h.make_user(db, "eve", hide_explicit=True)
    secret = music["Delta 3"]  # explicit
    h.listen(db, eve, Listen(secret, at(3, 2)), Listen(secret, at(3, 3)), Listen(music["Alpha 1"], at(3, 4)))
    assert totals(ask(db, eve, ["plays"])) == {"plays": 3}
    found = ask(db, eve, ["plays"], ["track"])
    assert rows(found, "plays") == {str(music["Alpha 1"].id): 1} and "hidden" in [
        w["code"] for w in found["warnings"]
    ]
    for by in ("artist", "album", "genre", "decade", "label"):
        text = json.dumps(ask(db, eve, ["plays"], [by]), default=str)
        assert "Delta" not in text, by
    request = ItemsRequest(dataset="listening", period=Period(preset="last_30"))
    behind = h.tracks_behind(db, eve, request)
    assert [i["track_id"] for i in behind["items"]] == [str(music["Alpha 1"].id)]


def test_how_many_artists_leaves_out_what_the_account_may_not_see(db: Session, music: Library) -> None:
    eve = h.make_user(db, "eve", hide_explicit=True)
    for month in (2, 3):
        h.listen(db, eve, Listen(music["Delta 3"], at(month, 2)), Listen(music["Alpha 1"], at(month, 4)))
    different = ["unique_artists", "unique_albums", "unique_genres"]
    seen = {"unique_artists": 1, "unique_albums": 1, "unique_genres": 1}
    before = {"from": "2026-02-01", "to": "2026-02-17"}
    # What is known of all plays was looked up for March by the time February is counted
    found = ask(db, eve, different, compare=before)
    assert totals(found) == totals(found, "previous") == seen


@pytest.mark.parametrize(
    ("metrics", "by", "more"),
    [
        (["consistency"], ["month"], {}),
        (["sessions"], ["track"], {}),
        (["nothing"], [], {}),
        (["plays"], ["nothing"], {}),
        (["plays"], [], {"filters": {"field": "genre", "op": "contains", "value": "rock"}}),
        (["plays"], [], {"filters": {"field": "artist", "op": "eq", "value": "Alpha"}}),
        (["plays"], [], {"filters": {"field": "weekday", "op": "eq", "value": "8"}}),
        (["plays"], [], {"filters": {"field": "track", "op": "eq", "value": "'; DROP TABLE tracks; --"}}),
    ],
)
def test_what_cannot_be_answered(
    db: Session, ana: User, metrics: list[str], by: list[str], more: dict[str, Any]
) -> None:
    with pytest.raises(ValidationFailed) as refused:
        ask(db, ana, metrics, by, **more)
    assert str(refused.value)


def test_the_ready_made_widgets_have_an_answer(db: Session, ana: User) -> None:
    """Each can be drawn with what comes back, in a week and in all time."""
    mine = [p for p in widgets.all_presets() if p.query["dataset"] in ("listening", "sessions")]
    assert len(mine) >= 30
    for preset in mine:
        assert widgets.reasons(preset.type, preset.question(), preset.options.get("metric")) == [], preset.key
        for period in ("last_30", "lifetime"):
            query = {
                **preset.question().model_dump(exclude={"period", "compare"}, exclude_none=True, mode="json")
            }
            found = h.ask(db, ana, query.pop("metrics"), query.pop("dimensions"), period=period, **query)
            assert found["totals"] and (found["rows"] or not preset.query["dimensions"] or preset.key == "top_playlists"
                                        or preset.key in NOTHING_KNOWN), preset.key  # fmt: skip


NOTHING_KNOWN = ("top_languages", "top_producers", "listening_moods")


# --- what others may see of it ---------------------------------------------------------------------------------------------------


def test_every_number_goes_through_the_door(db: Session) -> None:
    """Ana and her twin played the same, and Ana also what nobody else may know of. Asked for others, every number by every
    grouping is the same for both: also the ones nobody is shown today, the day something was first recorded, and "all time"."""
    w = sharing.world(db, rebuild=False)
    own = {"source_kind": "radio", "delivered": {"lossless": True, "network": "remote"}, "client": "hidden app", "wall_ms": 180_000,
           "covered_ms": 150_000, "context_type": "album", "speed": 1.25}  # fmt: skip
    both = {**own, "source_kind": "mix", "client": "web"}
    lately = sharing.at(2, 27)
    for user in (w.ana, w.twin):
        h.listen(
            db, user, *(Listen(w.lib["Alpha 3"], lately + timedelta(hours=n), more=both) for n in range(3))
        )
    hidden = w.secret["own"]
    h.listen(db, w.ana, *(Listen(hidden, sharing.at(1, 6) + timedelta(days=n), more=own) for n in range(3)),
             Listen(hidden, sharing.at(1, 9), 5_000, more=own))  # fmt: skip
    for user in (w.ana, w.twin):
        h.rebuild_now(db, user, now=NOW)
    ds = datasets.get("listening")
    assert ds is not None

    def seen(user: User, metrics: list[str], by: list[str], **query: Any) -> Any:
        asked = InsightsQuery.model_validate(
            {"dataset": "listening", "metrics": metrics, "dimensions": by, "limit": 100, **query}
        )
        try:
            with as_person(db, user):
                found = engine_module.answer(outside.OutsideContext(db, user, now=NOW), asked)
        except ValidationFailed:
            return None
        plain = json.loads(json.dumps(found, default=str))
        return {k: v for k, v in plain.items() if k not in ("computed_at", "as_of", "took_ms")}

    quarter = {"period": {"from": "2026-01-01", "to": "2026-03-18"}}
    everything = {"period": {"preset": "lifetime"}}
    alone = ["sessions", "recent_plays", "consistency"]  # what not every grouping takes
    others = [m.key for m in ds.metrics if m.key not in alone]
    together = [*([m] for m in alone), *(others[n : n + 6] for n in range(0, len(others), 6))]
    for by in ([], *([d.key] for d in ds.dimensions)):
        for metrics in together:
            theirs = seen(w.ana, metrics, by, **quarter)
            assert theirs == seen(w.twin, metrics, by, **quarter), (metrics, by)
            assert theirs is not None or metrics[0] in alone, (metrics, by)
        assert seen(w.ana, ["plays", "wall_ms"], by, **everything) == seen(
            w.twin, ["plays", "wall_ms"], by, **everything
        ), by
    recorded = seen(w.ana, ["wall_ms"], ["source_kind"], **quarter)["coverage"]
    assert {c["since"] for c in recorded if c["since"]} == {"2026-02-27"}
    filtered = 0
    for field in ds.filter_fields():
        for op in ("empty", "not_empty"):
            only = {"filters": {"field": field, "op": op}, **quarter}
            theirs = seen(w.ana, ["plays"], ["track"], **only)
            assert theirs == seen(w.twin, ["plays"], ["track"], **only), (field, op)
            filtered += theirs is not None
    assert filtered > 50
