"""Statistics cards (``services/insights/card_content.py``, ``cards.py``): what they say of a small history counted by hand, what
isn't said, designs, pictures, kept cards and the workflow action's ``make``."""

from __future__ import annotations

import io
import json
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artwork, InsightsCard, Notification, User
from sonara.services.insights import card_content, cards, outside
from sonara.services.insights.card_content import Built, CardAsk
from tests.helpers import complete_setup, login
from tests.insights_helpers import (
    PASSWORD,
    Library,
    Listen,
    days,
    forget_rollups,
    imported,
    listen,
    make_source,
    make_user,
    rebuild_now,
    set_preferences,
    small_library,
    song,
)
from tests.insights_sharing_helpers import NOW, at, world

pytestmark = pytest.mark.integration
ALL = {"preset": "lifetime"}


def ask(kind: str, period: dict[str, Any] | None = None, **more: Any) -> CardAsk:
    return CardAsk.model_validate({"kind": kind, "period": period or ALL, **more})


def build(
    db: Session, user: User, kind: str, period: dict[str, Any] | None = None, *, outside_only: bool = False,
    delay_days: int = 0, **more: Any,
) -> Built:  # fmt: skip
    return card_content.build(db, user, ask(kind, period, **more), outside_only=outside_only, delay_days=delay_days, now=NOW)  # fmt: skip


def said(built: Built) -> dict[str, Any]:
    assert built.content is not None, built.reason
    return built.content


def month(m: int) -> dict[str, Any]:
    last = {1: 31, 2: 28, 3: 31}[m]
    return {"from": f"2026-{m:02d}-01", "to": f"2026-{m:02d}-{last}"}


# --- what they say ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rollups", [True, False])
def test_favorites_and_rankings(db: Session, rollups: bool) -> None:
    w = world(db, rebuild=rollups)
    if not rollups:
        forget_rollups(db, w.ana)
    track = said(build(db, w.ana, "favorite_track"))
    assert (track["lead"]["title"], track["lead"]["detail"]) == ("Alpha 1", "Alpha")
    assert [(f["value"], f["label"]) for f in track["facts"]] == [("30", "plays"), ("1 h 30 min", "listened")]
    assert track["period"] == "Since January 2026"

    artist = said(build(db, w.ana, "favorite_artist"))
    assert artist["lead"]["title"] == "Alpha"
    assert [f["value"] for f in artist["facts"]] == ["31", "1 h 33 min", "2"]

    top = said(build(db, w.ana, "top_artists"))
    assert [(e["title"], e["value"]) for e in top["entries"]] == [("Alpha", "31 plays"), ("Beta", "20 plays"), ("Gamma", "10 plays")]  # fmt: skip
    assert [round(e["part"], 3) for e in top["entries"]] == [1.0, 0.645, 0.323]
    tracks = said(build(db, w.ana, "top_tracks", month(2), limit=1, unit="listened_ms"))
    assert [(e["title"], e["value"]) for e in tracks["entries"]] == [("Beta 1", "1 h")]
    assert tracks["period"] == "February 2026"


def test_listening_time(db: Session) -> None:
    w = world(db)
    january = build(db, w.ana, "listening_time", month(1))
    content = said(january)
    assert content["number"]["value"] == "1 h 21 min"  # 27 plays of 3 minutes
    assert [f["value"] for f in content["facts"]] == ["27", "1", "1"]
    trend = content["chart"]
    assert len(trend["labels"]) == 31 and trend["labels"][4] == "5 Jan"
    assert content["notes"] == ["Counted from 5 January 2026."]
    values = trend["series"][0]["values"]
    assert (
        values[:4] == [None] * 4 and values[4:] == [180_000.0] * 27
    )  # before the first play nothing is known
    assert january.basis["plays"] == 27 and january.basis["imported_plays"] == 0


def test_genres_and_taste(db: Session) -> None:
    w = world(db)
    built = build(db, w.ana, "genres")
    content = said(built)
    assert content["chart"]["labels"] == [
        "Test rock",
        "Test electronic",
    ]  # 31 and 20 of 51 plays with a genre
    assert content["chart"]["series"][0]["values"] == [0.6078, 0.3922]
    assert built.basis["coverage"] == 0.8361 and content["notes"] == ["84% of the plays have a known genre."]

    taste = said(build(db, w.ana, "taste_profile"))
    assert [(e["title"], e["value"]) for e in taste["entries"]] == [("Test rock", "61%"), ("Test electronic", "39%")]  # fmt: skip
    facts = {f["label"]: f["value"] for f in taste["facts"]}
    # Alpha (120 BPM) 31 times and Beta (128) 20 times: (31 * 120 + 20 * 128) / 51 = 123.1
    assert facts == {"most played decade": "1990s", "average tempo": "123 BPM"}
    assert taste["notes"][0] == "The tempo is an estimate from the sound."


def test_when_somebody_listens(db: Session) -> None:
    w = world(db)
    content = said(build(db, w.ana, "heatmap", month(2)))
    rows = {s["label"]: s["values"] for s in content["chart"]["series"]}
    # 1 to 20 February at 9:00, and 1 to 3 February at 18:00; 1 February 2026 is a Sunday
    assert [rows[d][9] for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")] == [3, 3, 3, 3, 3, 2, 3]
    assert [rows[d][18] for d in ("Mon", "Tue", "Wed", "Sun")] == [1, 1, 0, 1]
    assert sum(map(sum, rows.values())) == 23
    assert [f["value"] for f in content["facts"]] == ["Monday", "09:00 to 10:00"]
    others = said(build(db, w.ana, "heatmap", month(2), outside_only=True))
    assert others["chart"]["unit"] == "share"
    assert others["chart"]["series"][0]["values"][9] == 0.13  # 3 of 23, no count


def test_discoveries(db: Session) -> None:
    w = world(db)
    content = said(build(db, w.ana, "discovery", {"from": "2026-03-01", "to": "2026-03-18"}))
    assert content["number"] == {"value": "2", "label": "new tracks"}  # Gamma 1 and Alpha 2
    assert content["facts"] == [{"value": "1", "label": "new artist"}, {"value": "1", "label": "new album"}]
    assert content["lead"]["title"] == "Gamma" and "10 plays" in content["lead"]["detail"]
    assert build(db, w.ana, "discovery", month(1)).reason == "no_before"
    assert build(db, w.ana, "discovery", {"from": "2026-02-04", "to": "2026-02-05"}).reason is not None


def test_what_is_hidden_is_not_on_a_card_unless_asked(db: Session) -> None:
    w = world(db)
    assert said(build(db, w.ana, "favorite_track"))["lead"]["title"] == "Alpha 1"
    own = build(db, w.ana, "favorite_track", hide=False)
    assert said(own)["lead"]["title"] == "Secret own"  # 40 plays
    with pytest.raises(ValidationFailed):
        build(db, w.ana, "favorite_track", hide=False, outside_only=True)
    for kind in ("top_tracks", "top_artists", "listening_time", "genres", "heatmap", "discovery", "taste_profile"):  # fmt: skip
        mine, twins = (build(db, u, kind, month(2)).dump() for u in (w.ana, w.twin))
        assert mine == twins, kind


# --- what can't be said ------------------------------------------------------------------------------------------------------


def test_reasons(db: Session) -> None:
    w = world(db)
    none = {"from": "2020-01-01", "to": "2020-12-31"}
    for kind in card_content.KINDS:
        if kind in ("achievement", "blend"):
            continue
        built = build(db, w.ana, kind, none)
        assert (built.content, built.reason) == (None, "no_plays"), kind
        assert built.message
    assert build(db, w.ana, "genres", {"from": "2026-03-01", "to": "2026-03-18"}).reason == "not_enough"  # 11 plays  # fmt: skip
    assert build(db, w.ana, "top_tracks", {"from": "2026-03-01", "to": "2026-03-18"}).reason is None
    # others see nothing made of eleven plays, and no pattern of three weeks
    assert build(db, w.ana, "top_tracks", {"from": "2026-03-01", "to": "2026-03-18"}, outside_only=True).reason == "not_enough"  # fmt: skip
    assert build(db, w.ana, "heatmap", {"from": "2026-02-01", "to": "2026-02-27"}, outside_only=True).reason == "too_short"  # fmt: skip
    assert build(db, w.ana, "top_tracks", {"from": "2026-03-17", "to": "2026-03-18"}, outside_only=True,
                 delay_days=2).reason == "no_days"  # fmt: skip


def test_nobody_without_a_history(db: Session) -> None:
    quiet = make_user(db, "quiet")
    for kind in ("favorite_track", "listening_time", "heatmap", "taste_profile"):
        assert build(db, quiet, kind).reason == "no_plays"


def test_unknown_lengths_are_not_zero(db: Session) -> None:
    lib, ana = small_library(db), make_user(db, "ana")
    source = make_source(db, ana)
    for n in range(3):
        imported(db, ana, source, lib["Alpha 1"], at(3, 1 + n))
    only = build(db, ana, "listening_time", include_imported=True)
    assert only.reason == "no_length"
    track = said(build(db, ana, "favorite_track", include_imported=True))
    assert [f["label"] for f in track["facts"]] == ["plays"]  # no "0 min listened"
    assert build(db, ana, "favorite_track").reason == "no_plays"  # imported history only when asked for
    assert said(build(db, ana, "favorite_track", hide=False))["facts"][0]["value"] == "3"  # as in Statistics

    listen(db, ana, Listen(lib["Beta 1"], at(3, 5), 120_000))
    both = build(db, ana, "listening_time", include_imported=True)
    assert said(both)["number"]["value"] == "2 min"
    assert both.basis["unknown_length"] == 3 and both.basis["imported_plays"] == 3
    assert "25% of the plays have a known length." in said(both)["notes"]


def test_a_restricted_person(db: Session) -> None:
    lib = small_library(db)
    child = make_user(db, "child", hide_explicit=True)
    listen(
        db, child, *(Listen(lib["Delta 3"], at(3, 1, n)) for n in range(5)), Listen(lib["Delta 1"], at(3, 2))
    )
    for hide in (True, False):
        top = said(build(db, child, "top_tracks", hide=hide))
        assert [e["title"] for e in top["entries"]] == ["Delta 1"]


def test_bad_questions() -> None:
    for wrong in ({"kind": "devices"}, {"kind": "top_tracks", "limit": 11}, {"kind": "achievement"},
                  {"kind": "top_tracks", "subject_id": str(uuid.uuid4())}, {"kind": "top_tracks", "user": "x"}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            cards.ask_of(wrong)
    assert cards.ask_of({"kind": "genre_distribution"}).kind == "genres"


def test_periods_in_words() -> None:
    from datetime import date

    text = card_content.period_text
    assert text(date(2026, 5, 1), date(2026, 5, 31)) == "May 2026"
    assert text(date(2025, 1, 1), date(2025, 12, 31)) == "2025"
    assert text(date(2026, 1, 1), date(2026, 3, 31)) == "January to March 2026"
    assert text(date(2026, 3, 1), date(2026, 3, 18)) == "1 to 18 March 2026"
    assert text(date(2026, 2, 17), date(2026, 3, 18)) == "17 February to 18 March 2026"
    assert text(date(2025, 12, 17), date(2026, 3, 18)) == "17 December 2025 to 18 March 2026"
    assert text(date(2026, 3, 18), date(2026, 3, 18)) == "18 March 2026"


# --- a Blend -----------------------------------------------------------------------------------------------------------------------


def test_blend_card_is_only_for_oneself(db: Session) -> None:
    from tests.blend_helpers import entry, make_blend, member, snapshot
    from tests.blend_helpers import plays as blend_plays

    ana, ben, eve = (make_user(db, n) for n in ("ana", "ben", "eve"))
    lib = small_library(db)
    blend = make_blend(db, ana, ben, name="Kitchen", now=utcnow() - timedelta(days=20))
    blend.created_at = utcnow() - timedelta(days=20)
    people = [member(db, blend, ana)]
    snapshot(db, blend, [entry(lib["Alpha 1"], members=people), entry(lib["Beta 1"], members=people)],
             at=utcnow() - timedelta(days=19))  # fmt: skip
    blend_plays(db, ana, lib["Alpha 1"], 3, blend=blend)
    blend_plays(db, ben, lib["Beta 1"], 1, blend=blend)
    wanted = CardAsk.model_validate(
        {"kind": "blend_numbers", "period": {"preset": "last_30"}, "subject_id": str(blend.id)}
    )
    content = said(card_content.build(db, ana, wanted))
    assert content["lead"]["title"] == "Kitchen"
    assert {f["label"]: f["value"] for f in content["facts"]} == {
        "listened": "12 min", "plays": "4", "tracks": "2", "listeners": "2"}  # fmt: skip
    assert card_content.build(db, eve, wanted).reason == "gone"  # she isn't in it
    with pytest.raises(ValidationFailed):
        card_content.build(db, ana, wanted, outside_only=True)


# --- designs ------------------------------------------------------------------------------------------------------------------------


def _file(**design: Any) -> dict[str, Any]:
    return {"format": "sonara.insights_card", "version": 1, "name": "Mine", "design": design}


def test_designs(db: Session) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    assert cards.design_of(db, ana).colors.accent == "#ed7637"  # Ink
    mine = cards.save_design(db, ana, _file(format="wide", layout="poster"), ref="abc")
    assert cards.design_of(db, ana, str(mine.id)).format == "wide"
    assert cards.design_of(db, ana).format == "square"
    cards.set_default(db, ana, mine.id)
    other = cards.save_design(db, ana, _file(format="story"), name="Other")
    assert cards.design_of(db, ana).format == "wide"
    cards.set_default(db, ana, other.id)
    assert cards.design_of(db, ana).format == "story"
    cards.set_default(db, ana, None)
    assert cards.design_of(db, ana).format == "square"
    assert [d.name for d in cards.designs(db, ana)] == ["Mine", "Other"]
    again = cards.save_design(db, ben, cards.design_file(db, ana, mine.id))
    assert (again.name, again.design) == ("Mine", mine.design)
    with pytest.raises(NotFound):
        cards.design_of(db, ben, mine.id)
    with pytest.raises(NotFound):
        cards.delete_design(db, ben, mine.id)
    with pytest.raises(NotFound):
        cards.design_of(db, ana, "neon")
    cards.delete_design(db, ana, mine.id)
    assert [d.name for d in cards.designs(db, ana)] == ["Other"]


@pytest.mark.parametrize("wrong", [
    {"background": "url(https://example.com/a.png)"}, {"colors": {"background": ["#ffffff"], "text": "#fffffe"}},
    {"colors": {"background": ["red"]}}, {"format": "poster"}, {"svg": "<script>"},
])  # fmt: skip
def test_designs_are_data(db: Session, wrong: dict[str, Any]) -> None:
    ana = make_user(db, "ana")
    with pytest.raises(ValidationFailed) as exc:
        cards.design_of(db, ana, wrong)
    assert all(field.startswith("design") for field in exc.value.details["fields"])  # type: ignore[index]
    with pytest.raises(ValidationFailed):
        cards.save_design(db, ana, _file(**wrong))


# --- pictures ----------------------------------------------------------------------------------------------------------------------------


def _cover(db: Session, album_id: uuid.UUID | None, color: str) -> Artwork:
    from sonara.services.library import artwork

    out = io.BytesIO()
    Image.new("RGB", (640, 640), color).save(out, "PNG")
    row = artwork.store_image(db, out.getvalue(), source="embedded")
    album = db.get(Album, album_id)
    assert album is not None
    album.artwork_id = row.id
    db.commit()
    return row


def test_pictures(db: Session, tmp_path: Any) -> None:
    w = world(db)
    cover = _cover(db, w.lib["Alpha 1"].album_id, "#2266cc")
    question = ask("top_tracks", month(2), limit=3)
    built = cards.content(db, w.ana, question, now=NOW)
    assert built.pictures == {"p0": str(cover.id)}
    assert str(cover.id) not in str(built.content)
    design = cards.design_of(db, w.ana, {"format": "wide"})
    png = cards.picture(db, w.ana, built, design, "png")
    with Image.open(io.BytesIO(png.data)) as image:
        assert image.size == (1200, 630)
    svg = cards.picture(db, w.ana, built, design, "svg")
    text = svg.data.decode()
    assert svg.media_type == "image/svg+xml" and "Beta 1" in text and "data:image/" in text
    assert "http://" not in text.replace("http://www.w3.org", "") and "https://" not in text
    assert "Ana" not in text  # the name only when the design shows it
    named = cards.design_of(db, w.ana, {"format": "wide", "show_name": True})
    assert "Ana" in cards.picture(db, w.ana, built, named, "svg").data.decode()


def test_a_picture_is_drawn_once(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.insights.render import cards as render

    w = world(db)
    drawn = []
    real = render.draw
    monkeypatch.setattr(render, "draw", lambda *a, **k: drawn.append(1) or real(*a, **k))
    built = cards.content(db, w.ana, ask("favorite_track"), now=NOW)
    design = cards.design_of(db, w.ana)
    first = cards.picture(db, w.ana, built, design)
    assert cards.picture(db, w.ana, built, design) == first
    assert len(drawn) == 1
    cards.picture(db, w.ana, built, cards.design_of(db, w.ana, "plain"))
    assert len(drawn) == 2


# --- kept cards --------------------------------------------------------------------------------------------------------------------------------


def test_a_kept_card_stays_as_it_was(db: Session) -> None:
    w = world(db)
    row = cards.keep(db, w.ana, ask("favorite_track"), cards.design_of(db, w.ana, "plain"), now=NOW)
    assert row.title == "Favorite track, Since January 2026"
    assert (row.first_day.isoformat(), row.last_day.isoformat()) == ("2026-01-05", "2026-03-18")  # type: ignore[union-attr]
    listen(db, w.ana, *(Listen(w.lib["Beta 1"], at(3, 11, n)) for n in range(20)))
    assert cards.out(cards.get(db, w.ana, row.id))["content"]["lead"]["title"] == "Alpha 1"
    assert cards.file_of(db, w.ana, row, "png").data[:4] == b"\x89PNG"
    with pytest.raises(NotFound):
        cards.get(db, w.twin, row.id)
    with pytest.raises(NotFound):
        cards.delete_card(db, w.twin, row.id)
    with pytest.raises(Conflict) as exc:
        cards.keep(db, w.ana, ask("favorite_track", {"from": "2020-01-01", "to": "2020-01-31"}), cards.design_of(db, w.ana))  # fmt: skip
    assert exc.value.details == {"reason": "empty", "code": "no_plays"}
    cards.delete_card(db, w.ana, row.id)
    assert cards.listing(db, w.ana) == []


def test_history_deleted(db: Session) -> None:
    """A kept card goes with the days it counted, and nobody else's does."""
    w = world(db)
    design = cards.design_of(db, w.ana)
    january = cards.keep(
        db, w.ana, ask("top_tracks", {"from": "2026-01-01", "to": "2026-01-31"}), design, now=NOW
    )
    march = cards.keep(
        db, w.ana, ask("top_tracks", {"from": "2026-03-01", "to": "2026-03-31"}), design, now=NOW
    )
    twins = cards.keep(
        db, w.twin, ask("top_tracks", {"from": "2026-03-01", "to": "2026-03-31"}), design, now=NOW
    )
    db.commit()
    assert outside.history_deleted(db, w.ana.id, since=at(3, 5)) == 1
    db.commit()
    assert [c.id for c in cards.listing(db, w.ana)] == [january.id] and march.id != january.id
    assert [c.id for c in cards.listing(db, w.twin)] == [twins.id]
    outside.history_deleted(db, w.ana.id)
    db.commit()
    assert cards.listing(db, w.ana) == []


def test_for_workflows(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``action.insights.card`` calls."""
    w = world(db)
    monkeypatch.setattr(cards, "FLOW_CARDS", 2)
    how: dict[str, Any] = {
        "kind": "genre_distribution",
        "period": ALL,
        "design": None,
        "image": "svg",
        "by": "flow",
    }
    made = cards.make(db, w.ana, key="run-1:card", notify=True, **how)
    assert made.url == f"/insights/shared?card={made.id}" and made.size_bytes > 1000
    again = cards.make(db, w.ana, key="run-1:card", notify=True, **how)
    assert again.id == made.id
    told = db.scalars(select(Notification).where(Notification.user_id == w.ana.id)).all()
    assert [n.title for n in told] == ["Your statistics card is ready"]
    with pytest.raises(NotFound):
        cards.make(db, w.ana, **{**how, "design": "neon"})
    with pytest.raises(ValidationFailed):
        cards.make(db, w.ana, **{**how, "kind": "nothing"})
    for n in (2, 3):
        cards.make(db, w.ana, key=f"run-{n}:card", **how)
    kept = db.scalar(select(func.count()).select_from(InsightsCard).where(InsightsCard.user_id == w.ana.id))
    assert kept == 2  # of those workflows made, the newest


def test_another_persons_design_or_card(db: Session) -> None:
    w = world(db, plays=False, rebuild=False)
    design = cards.save_design(db, w.ana, _file())
    with pytest.raises(NotFound):
        cards.make(db, w.twin, kind="top_tracks", period=ALL, design=str(design.id))


# --- many rows ------------------------------------------------------------------------------------------------------------------------------------


def test_size(db: Session) -> None:
    """Every kind over 20,000 plays of 2,000 tracks, counted within the time of a request."""
    import time

    from sqlalchemy import text

    lib: Library = small_library(db)
    ana = make_user(db, "ana")
    artist = lib.artists["Alpha"]
    db.execute(text("""INSERT INTO tracks (id, title, title_normalized, duration_ms)
SELECT gen_random_uuid(), 'Many ' || n, 'many ' || n, 200000 FROM generate_series(1, 2000) n"""))  # fmt: skip
    db.execute(text("""INSERT INTO track_artists (track_id, artist_id, role, position)
SELECT id, :artist, 'primary', 0 FROM tracks WHERE title LIKE 'Many %'"""), {"artist": artist})  # fmt: skip
    db.execute(text("""INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, played_ms, duration_ms, counted)
SELECT gen_random_uuid(), :user, t.id, 'many-' || t.n || '-' || k, CAST(:start AS timestamptz) + (t.n * 10 + k) * interval '40 minutes',
  180000, 200000, true
FROM (SELECT id, row_number() OVER (ORDER BY id) AS n FROM tracks WHERE title LIKE 'Many %') t, generate_series(0, 9) k"""),
               {"user": ana.id, "start": at(1, 1) - timedelta(days=500)})  # fmt: skip
    db.commit()
    rebuild_now(db, ana, now=NOW)
    slowest = {}
    for kind in ("top_tracks", "top_artists", "listening_time", "heatmap", "favorite_artist"):
        started = time.perf_counter()
        assert said(build(db, ana, kind))["kind"] == kind
        slowest[kind] = time.perf_counter() - started
    assert build(db, ana, "taste_profile").reason == "no_genres"
    assert max(slowest.values()) < 5, slowest


def test_preferences_turn_it_off(db: Session) -> None:
    w = world(db, plays=False, rebuild=False)
    assert outside.why_not(db, w.ana) == "sharing"  # the server's switch is off by default
    set_preferences(db, w.ana, enabled=False)
    from tests.insights_sharing_helpers import allow

    allow(db)
    assert outside.why_not(db, w.ana) == "person" and outside.why_not(db, w.twin) is None


# --- in the API ------------------------------------------------------------------------------------------------------

URL = "/api/v1/insights/cards"


def test_chosen_drawn_kept_and_deleted(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    world(db)
    api = login(TestClient(app), "ana", PASSWORD)
    choices = api.get(f"{URL}/options").json()
    assert [k["key"] for k in choices["kinds"]] == list(card_content.KINDS)
    assert {k["key"] for k in choices["kinds"] if not k["outside"]} == {"blend"}
    assert [d["ref"] for d in choices["designs"] if d["is_default"]] == ["ink"]

    asked = {
        "card": {"kind": "top_artists", "period": {"from": "2026-01-01", "to": "2026-03-31"}},
        "design": "daylight",
    }
    seen = api.post(f"{URL}/preview", json=asked).json()
    assert [(e["title"], e["value"]) for e in seen["content"]["entries"]] == [
        ("Alpha", "31 plays"), ("Beta", "20 plays"), ("Gamma", "10 plays")]  # fmt: skip
    assert (
        seen["basis"]["plays"] == 61 and seen["reason"] is None and "The artists you hide." in seen["hidden"]
    )
    assert (seen["first_day"], seen["notes"], seen["changed"]) == ("2026-01-01", [], [])
    drawn = api.client.post(f"{URL}/picture?image=svg", json=asked, headers=api._headers())
    assert drawn.status_code == 200 and drawn.headers["content-type"].startswith("image/svg+xml")
    assert "private" in drawn.headers["cache-control"] and "x-insights-notes" not in drawn.headers

    made = api.post(URL, json={**asked, "title": "My spring"})
    assert made.status_code == 201, made.text
    card = made.json()
    assert card["title"] == "My spring" and card["origin"] == "user" and card["content"] == seen["content"]
    assert api.get(f"{URL}/{card['id']}").json() == card
    assert [c["id"] for c in api.get(URL).json()["items"]] == [card["id"]]
    assert api.get(f"{URL}/{card['id']}.png").content[:4] == b"\x89PNG"
    stranger = login(TestClient(app), "twin", PASSWORD)
    for path in (f"{URL}/{card['id']}", f"{URL}/{card['id']}.svg"):
        assert stranger.get(path).status_code == 404
    assert stranger.delete(f"{URL}/{card['id']}").status_code == 404
    assert api.delete(f"{URL}/{card['id']}").status_code == 204 and api.get(URL).json()["items"] == []


def test_what_a_card_cannot_say_in_the_api(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    make_user(db, "new")
    api = login(TestClient(app), "new", PASSWORD)
    nothing = api.post(f"{URL}/preview", json={"card": {"kind": "top_tracks"}}).json()
    assert nothing["content"] is None and nothing["reason"] == "no_plays" and nothing["message"]
    for path in (f"{URL}/picture", URL):
        refused = api.post(path, json={"card": {"kind": "top_tracks"}})
        assert refused.status_code == 409 and refused.json()["error"]["details"] == {
            "reason": "empty",
            "code": "no_plays",
        }
    for wrong in (
        {"kind": "nope"},
        {"kind": "top_tracks", "limit": 50},
        {"kind": "blend"},
        {"kind": "genres", "user_id": "x"},
    ):
        assert api.post(f"{URL}/preview", json={"card": wrong}).status_code == 422


def test_designs_in_the_api(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    make_user(db, "ana")
    api = login(TestClient(app), "ana", PASSWORD)
    colors = {"background": ["#ffffff"], "text": "#eeeeee", "accent": "#222222"}
    refused = api.post(f"{URL}/designs", json={"name": "Pale", "design": {"colors": colors}})
    assert refused.status_code == 422 and "design.colors.text" in refused.json()["error"]["details"]["fields"]
    moved = api.post(
        f"{URL}/preview", json={"card": {"kind": "top_tracks"}, "design": {"colors": colors}}
    ).json()
    assert moved["changed"] == [
        "colors.text"
    ]  # while somebody is still choosing, the nearest that can be read
    made = api.post(f"{URL}/designs", json={"name": "Mine", "design": {"colors": moved["design"]["colors"]}})
    assert made.status_code == 201, made.text
    ref = made.json()["ref"]
    assert api.put(f"{URL}/designs/default", json={"design_id": ref}).json()["items"][-1]["is_default"]
    assert api.patch(f"{URL}/designs/{ref}", json={"name": "Still mine"}).json()["name"] == "Still mine"
    file = api.get(f"{URL}/designs/{ref}/file").json()
    copy = api.post(f"{URL}/designs", json={"file": file, "name": "A copy"}).json()
    assert copy["design"] == made.json()["design"] and copy["name"] == "A copy" and copy["ref"] != ref
    assert api.post(f"{URL}/designs", json={"name": "Nothing"}).status_code == 422
    assert api.delete(f"{URL}/designs/{ref}").status_code == 204
    assert [d["ref"] for d in api.get(f"{URL}/designs").json()["items"] if d["own"]] == [copy["ref"]]


def test_names_nothing_can_draw_are_said(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    ana = make_user(db, "ana")
    odd = song(db, "\U00013000\U00013001 live", artist="Somebody")  # hieroglyphs: no font here has them
    days(db, ana, {utcnow().date() - timedelta(days=3): 3}, track=odd)
    api = login(TestClient(app), "ana", PASSWORD)
    asked = {"card": {"kind": "favorite_track", "period": {"preset": "last_30"}}}
    (note,) = api.post(f"{URL}/preview", json=asked).json()["notes"]
    drawn = api.client.post(f"{URL}/picture", json=asked, headers=api._headers())
    assert json.loads(unquote(drawn.headers["x-insights-notes"])) == [note]


def test_the_answers_are_the_renderers_own() -> None:
    """The models of the API name exactly the fields the renderer reads: a new one must be named in both."""
    from sonara.schemas import insights_sharing as api
    from sonara.services.insights.render import cards as drawing
    from sonara.services.insights.render.spec import ChartSpec, Series

    for ours, theirs in ((api.ChartOut, ChartSpec), (api.ChartSeriesOut, Series), (api.CardFactOut, drawing.Fact),
                         (api.CardEntryOut, drawing.Entry), (api.CardContentOut, drawing.CardContent),
                         (api.CardDesignOut, drawing.CardDesign), (api.CardColorsOut, drawing.CardColors)):  # fmt: skip
        assert set(ours.model_fields) == set(theirs.model_fields), ours.__name__
