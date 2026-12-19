"""Phase 43: the taste profile as a file. The same numbers as on its page, in every format; what isn't known stays empty."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from pypdf import PdfReader
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import InsightsExport, Track, User
from sonara.services.insights import exports, preferences
from sonara.services.insights import query as engine
from sonara.services.insights.exports import Ask
from sonara.services.insights.query import Period
from sonara.services.insights.taste import profile
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

MARCH = {"from": "2026-03-01", "to": "2026-03-18"}


def _file(db: Session, user: User, dispatched: Any | None = None, **wanted: Any) -> bytes:
    ctx = engine.context(db, user, now=NOW)
    row = exports.create(ctx, Ask.model_validate({"kind": "taste", **wanted}), at_once=True, actor_id=user.id)
    db.commit()
    if row.status != "ready":
        assert dispatched is not None
        h.run_jobs_inline(dispatched)
        db.expire_all()
        row = db.get_one(InsightsExport, row.id)
    assert (row.status, row.kind) == ("ready", "taste"), row.error
    return exports.download(db, user, row.id)[0].read_bytes()


def _play(db: Session, user: User, track: Track, day: date, times: int) -> None:
    noon = datetime(day.year, day.month, day.day, 12)
    h.listen(db, user, *(Listen(track, noon + timedelta(minutes=10 * n), 180_000) for n in range(times)))


def _world(db: Session, user: User) -> None:
    """30 plays in March: 20 of a rock song of 2010 (120 BPM, energy 0.8), 10 of a jazz cover nothing else is known about."""
    rock = h.song(db, "Rock song", artist="=Rocker", genres=["Rock"], year=2010, bpm=120, energy=0.8, versions=["original"])  # fmt: skip
    jazz = h.song(db, "Jazz cover", artist="Jazzer", genres=["Jazz"], versions=["cover"])
    _play(db, user, rock, date(2026, 3, 2), 20)
    _play(db, user, jazz, date(2026, 3, 3), 10)


def _csv(raw: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(raw.decode(), newline="")))


def test_the_numbers_of_the_page(db: Session) -> None:
    ana = h.make_user(db, "ana")
    _world(db, ana)
    rows = _csv(_file(db, ana, format="csv", period=MARCH))
    whole = {r["measure"]: (r["title"], r["value"], r["unit"]) for r in rows if not r["group_1"]}
    page = profile.taste_page(engine.context(db, ana, now=NOW), Period.model_validate(MARCH))
    assert {t["key"] for t in page["traits"]} <= set(whole)
    assert whole["repeats"] == ("Songs played again", "93.3", "percent")  # 28 of 30
    assert whole["repeats_plays_per_recording"][1:] == ("15.0", "ratio")
    assert whole["older_music"][1:] == ("100.0", "percent")  # of the 20 plays whose year is known
    assert whole["older_music_middle_year"][1:] == ("2010", "year")
    assert whole["tempo_middle"][1:] == ("120", "bpm")
    # nothing is known from before March, so every song would count as new; and it takes three months to compare any
    assert whole["exploration"][1] == whole["consistency"][1] == ""
    shares = [(r["group_1"], r["value_1"], r["measure"], r["value"]) for r in rows if r["group_1"]]
    assert ("genre", "Rock", "plays_share", "66.7") in shares and (
        "genre",
        "Jazz",
        "plays_share",
        "33.3",
    ) in shares
    assert ("artist", "'=Rocker", "plays_share", "66.7") in shares  # no formula for a spreadsheet
    assert ("version_type", "Cover", "plays_share", "33.3") in shares
    # the same numbers, one a line
    listed = [json.loads(line) for line in _file(db, ana, format="jsonl", period=MARCH).decode().splitlines()]
    assert len(listed) == len(rows)
    assert next(r for r in listed if r["measure"] == "repeats")["value"] == 93.3
    assert next(r for r in listed if r["measure"] == "exploration")["value"] is None


def test_json_has_the_sentences_and_how_much_is_known(db: Session) -> None:
    ana = h.make_user(db, "ana")
    _world(db, ana)
    preferences.update(db, ana, {"taste_since": "2026-03-03"})
    db.commit()
    whole = json.loads(_file(db, ana, format="json"))  # without a period: the last year
    assert (whole["format"], whole["since"], whole["from_day"]) == (
        "sonara-insights-taste",
        "2026-03-03",
        "2026-03-03",
    )
    assert (whole["plays"], whole["recordings"], whole["period"]["to"]) == (10, 1, "2026-03-18")
    parts = {p["id"]: p for p in whole["parts"] if p["id"]}
    few = parts["repeats"]
    assert few["note"] == "Not enough data: 10 plays say something about this, and it takes 20."
    assert few["result"]["totals"]["repeats"]["value"] is None
    preferences.update(db, ana, {"taste_since": None})
    db.commit()
    energy = next(p for p in json.loads(_file(db, ana, format="json"))["parts"] if p["id"] == "energy")
    assert (energy["result"]["basis"], energy["result"]["totals"]["energy"]["value"]) == ("estimated", 0.8)
    assert {k: energy["result"]["coverage"][0][k] for k in ("known", "total")} == {"known": 20, "total": 30}
    assert "popular" in whole["parts"][-1]["text"]


def test_a_pdf_of_it(db: Session, dispatched: Any) -> None:
    ana = h.make_user(db, "ana")
    _world(db, ana)
    raw = _file(db, ana, dispatched, format="pdf", period=MARCH)
    said = " ".join("\n".join(page.extract_text() for page in PdfReader(io.BytesIO(raw)).pages).split())
    for trait in profile.taste_page(engine.context(db, ana, now=NOW), Period.model_validate(MARCH))["traits"]:
        assert trait["sentence"] in said, trait["key"]
    for words in ("It says nothing about you as a person.", "Rock", "2010", "known for 20 of 30 plays", "Energy (estimated)"):  # fmt: skip
        assert words in said, words


def test_only_your_own_and_only_what_you_may_see(db: Session, dispatched: Any) -> None:
    ana, bea = h.make_user(db, "ana"), h.make_user(db, "bea")
    _world(db, ana)
    plain = h.song(db, "Plain", artist="Somebody", genres=["Folk"])
    _play(db, bea, plain, date(2026, 3, 2), 20)
    explicit = h.song(db, "Loud", artist="Shouter", genres=["Metal"], explicit=True)
    _play(db, bea, explicit, date(2026, 3, 3), 20)
    raw = _file(db, bea, format="json", period=MARCH).decode()
    assert "Shouter" in raw and "Rocker" not in raw
    bea.restrictions = {"hide_explicit": True}
    db.commit()
    for fmt in ("csv", "jsonl", "json"):
        raw = _file(db, bea, format=fmt, period=MARCH).decode()
        assert "Somebody" in raw and "Shouter" not in raw and "Metal" not in raw, fmt


def test_a_period_that_makes_no_sense_is_refused(db: Session) -> None:
    ana = h.make_user(db, "ana")
    for wrong in ({"from": "2026-03-10", "to": "2026-03-01"}, {"dashboard_id": "x"}):
        with pytest.raises((ValidationFailed, ValueError)):
            _file(db, ana, format="csv", **({"period": wrong} if "from" in wrong else wrong))
