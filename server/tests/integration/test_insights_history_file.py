"""Phase 43: the listening history as a file. What a line of it says, in all three forms; what isn't known stays empty; what
a person may not see has no name; a long history is written a month at a time and goes on where it stopped; and Sonara
Migration reads the file again, here and for somebody else."""

from __future__ import annotations

import csv
import io
import json
import time
import tracemalloc
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.csv import plain_cell
from sonara.models import ListeningEvent, ListeningEventSource, MigrationJob, MigrationSource, Track, User
from sonara.services import imported_history
from sonara.services.insights import exports, history_file, jobs
from sonara.services.insights.exports import Ask
from sonara.services.insights.query import Context, context
from sonara.services.migrate import engine as migration
from sonara.services.migrate import instance, plans, sources, uploads
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

MBID = "11111111-2222-4333-8444-555555555555"
ISRC = "GBAYE9400123"


def ctx_of(db: Session, user: User) -> Context:
    return context(db, user, now=NOW)


def ask(fmt: str = "jsonl", **more: Any) -> Ask:
    return Ask.model_validate({"kind": "history", "format": fmt, **more})


def written(db: Session, user: User, fmt: str = "jsonl", **more: Any) -> bytes:
    """The file, made while the person waits."""
    row = exports.create(ctx_of(db, user), ask(fmt, **more), at_once=True)
    db.commit()
    assert row.status == "ready", row.error
    path, _, _ = exports.download(db, user, row.id)
    return path.read_bytes()


def lines(raw: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in raw.decode().splitlines()]


def table(raw: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(raw.decode(), newline="")))


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


# --- what it says -----------------------------------------------------------------------------------------------------------


def test_a_line_for_every_play(db: Session, ana: User, ben: User) -> None:
    h.set_timezone(db, ana, "Asia/Tokyo")  # nine hours ahead: 23:30 UTC is the next day there
    phone, imports = h.make_device(db, ana, "Phone"), h.make_source(db, ana)
    song = h.song(db, "Alpha", artist="One", album="First", featured=["Two"], duration_ms=200_000)
    song.isrc, song.musicbrainz_recording_id = ISRC, uuid.UUID(MBID)
    db.commit()
    first, second, old, gone = h.listen(
        db, ana,
        Listen(song, datetime(2026, 3, 1, 23, 30, tzinfo=UTC), 190_000,
               more={"device_id": phone.id, "client": "web", "source_kind": "playlist", "offline": True}),
        Listen(song, datetime(2026, 3, 2, 10, 0, tzinfo=UTC), 4_000, more={"device_id": phone.id}),
        Listen(None, date(2019, 5, 4), None, source=imports, title="Old song", artist="Somebody"),
        Listen(None, datetime(2026, 3, 3, 8, 0, tzinfo=UTC), 60_000, duration_ms=120_000, title="Deleted", artist="Gone"),
    )  # fmt: skip
    h.listen(db, ben, Listen(song, datetime(2026, 3, 1, 12, 0, tzinfo=UTC)))  # somebody else's play
    server = instance.instance_id(db)

    found = lines(written(db, ana))
    assert [p["id"] for p in found] == [
        f"{server}:{i}" for i in (old, first, second, gone)
    ]  # the oldest first
    assert list(found[0]) == list(history_file.FIELDS)
    assert found[1] == {
        "v": 1, "id": f"{server}:{first}", "started_at": "2026-03-01T23:30:00Z", "ended_at": "2026-03-01T23:33:10Z",
        "time_precision": "second", "local_date": "2026-03-02", "played_ms": 190_000, "duration_ms": 200_000,
        "counted": True, "completed": True, "skipped": False, "title": "Alpha", "artists": ["One", "Two"],
        "album": "First", "isrc": ISRC, "musicbrainz_recording_id": MBID, "origin": "sonara", "imported_with": None,
        "device": "Phone", "client": "web", "source": "playlist", "offline": True, "continued_in": None,
        "hidden": False,
    }  # fmt: skip
    assert (found[2]["counted"], found[2]["skipped"], found[2]["played_ms"]) == (False, True, 4_000)
    # an import that only knew the day, and not how long: that stays unknown, it isn't 0
    assert found[0]["played_ms"] is None and found[0]["ended_at"] is None and found[0]["duration_ms"] is None
    assert (found[0]["time_precision"], found[0]["local_date"], found[0]["origin"]) == (
        "day",
        "2019-05-04",
        "import",
    )
    assert found[0]["imported_with"] == imports.adapter
    assert (found[0]["title"], found[0]["artists"], found[0]["album"]) == ("Old song", ["Somebody"], None)
    assert (found[3]["title"], found[3]["hidden"]) == ("Deleted", False)

    whole = json.loads(written(db, ana, "json"))
    assert whole["plays"] == found
    assert {k: v for k, v in whole.items() if k in ("format", "version", "instance", "time_zone")} == {
        "format": "sonara-history", "version": 1, "instance": server, "time_zone": "Asia/Tokyo",
    }  # fmt: skip
    cells = table(written(db, ana, "csv"))
    assert tuple(cells[0]) == history_file.FIELDS
    assert cells[0]["played_ms"] == "" and cells[1]["played_ms"] == "190000"
    assert (cells[1]["artists"], cells[1]["counted"], cells[1]["offline"]) == ("One; Two", "true", "true")

    march = lines(written(db, ana, period={"from": "2026-03-02", "to": "2026-03-02"}))
    assert [p["id"] for p in march] == [f"{server}:{i}" for i in (first, second)]  # days of their own zone


def test_a_play_that_went_on_elsewhere_names_the_next_part(db: Session, ana: User) -> None:
    song = h.song(db, "Alpha", duration_ms=200_000)
    at = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    second = h.listen(db, ana, Listen(song, at + timedelta(minutes=2), 100_000))[0]
    client = db.get_one(ListeningEvent, second).client_event_id
    first = h.listen(
        db, ana, Listen(song, at, 90_000, counted=False, skipped=False, more={"continued_by": client})
    )[0]
    found = lines(written(db, ana))
    assert [(p["id"].endswith(str(first)), p["continued_in"]) for p in found] == [
        (True, f"{instance.instance_id(db)}:{second}"), (False, None),
    ]  # fmt: skip


def test_nothing_in_a_cell_is_run_as_a_formula(db: Session, ana: User) -> None:
    bad = "=HYPERLINK(1)"
    song = h.song(db, bad, artist="@SUM(1)", album="+1", duration_ms=200_000)
    device = h.make_device(db, ana, "-2+3")
    h.listen(db, ana,
             Listen(song, datetime(2026, 3, 1, 12, tzinfo=UTC), more={"device_id": device.id, "client": "=c", "source_kind": "+s"}),
             Listen(None, datetime(2026, 3, 2, 12, tzinfo=UTC), title="\t=1", artist="\uff1d1"))  # fmt: skip
    found = table(written(db, ana, "csv"))
    for row in found:
        for name, cell in row.items():
            assert not cell.lstrip("\t\r\n ").startswith(("=", "+", "-", "@", "\uff1d")), (name, cell)
    assert [found[0][n] for n in ("title", "artists", "album", "device", "client", "source")] == [
        "'=HYPERLINK(1)", "'@SUM(1)", "'+1", "'-2+3", "'=c", "'+s",
    ]  # fmt: skip
    assert plain_cell(found[0]["title"]) == bad
    assert lines(written(db, ana))[0]["title"] == bad  # no spreadsheet reads JSON


def test_what_an_account_may_not_see_has_no_name(db: Session, ana: User) -> None:
    kid = h.make_user(db, "kid", hide_explicit=True)
    library = h.small_library(db)
    for person in (kid, ana):
        h.listen(db, person, Listen(library["Delta 3"], datetime(2026, 3, 1, 12, tzinfo=UTC)),
                 Listen(library["Delta 1"], datetime(2026, 3, 2, 12, tzinfo=UTC)))  # fmt: skip
    for fmt in ("jsonl", "json", "csv"):
        assert b"Delta 3" not in written(db, kid, fmt)
        assert b"Delta 3" in written(db, ana, fmt)
    hidden, seen = lines(written(db, kid))
    assert (
        hidden["hidden"] and hidden["title"] is None and hidden["artists"] == [] and hidden["album"] is None
    )
    assert hidden["played_ms"] == 180_000  # that they played something is theirs
    assert (seen["hidden"], seen["title"]) == (False, "Delta 1")


def test_imports_kept_out_of_statistics_are_kept_out_and_it_says_so(db: Session, ana: User) -> None:
    song, imports = h.song(db, "Alpha"), h.make_source(db, ana)
    h.imported(db, ana, imports, song, datetime(2026, 3, 1, 12, tzinfo=UTC))
    h.listen(db, ana, Listen(song, datetime(2026, 3, 2, 12, tzinfo=UTC)))
    assert len(lines(written(db, ana))) == 2
    imported_history.save(db, ana, {"statistics": False})
    db.commit()
    row = exports.create(ctx_of(db, ana), ask(), at_once=True)
    assert exports.out(db, row)["notes"] == [
        "Imported plays aren't in this file: you keep them out of Statistics and Insights."
    ]
    assert [p["origin"] for p in lines(exports.download(db, ana, row.id)[0].read_bytes())] == ["sonara"]


def test_somebody_without_a_history_gets_an_empty_file(db: Session, ana: User) -> None:
    assert written(db, ana) == b""
    assert written(db, ana, "csv").decode() == ",".join(history_file.FIELDS) + "\r\n"
    whole = json.loads(written(db, ana, "json"))
    assert whole["plays"] == [] and whole["format"] == "sonara-history"


# --- long ones --------------------------------------------------------------------------------------------------------------


def test_a_long_one_is_made_in_a_job(
    db: Session, ana: User, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exports, "AT_ONCE", 3)
    h.days(db, ana, {date(2026, 1, 5): 2, date(2026, 2, 5): 2})
    at_once = written(
        db, ana, "json", period={"from": "2026-01-01", "to": "2026-01-31"}
    )  # two plays: at once
    assert len(json.loads(at_once)["plays"]) == 2
    with h.recorded_signals() as seen:
        row = exports.create(ctx_of(db, ana), ask("json"), at_once=True, notify=True)
        db.commit()
        assert row.status == "queued" and exports.out(db, row)["job_id"] is not None
        assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert row.status == "ready" and seen.names.count("export_finished") == 1
    path, name, media = exports.download(db, ana, row.id)
    assert (
        name.startswith("sonara-listening-history-")
        and name.endswith(".json")
        and media == "application/json"
    )
    assert [p["local_date"] for p in json.loads(path.read_bytes())["plays"]] == ["2026-01-05"] * 2 + [
        "2026-02-05"
    ] * 2


@pytest.mark.parametrize("fmt", ["json", "jsonl", "csv"])
def test_a_job_that_stopped_goes_on_with_the_next_month(
    db: Session, ana: User, dispatched: Any, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    monkeypatch.setattr(history_file, "BATCH", 1)  # every play is a piece of its own
    h.days(db, ana, {date(2026, 1, 5): 2, date(2026, 2, 5): 3, date(2026, 3, 5): 1})
    expected = written(db, ana, fmt)
    real, read = history_file.Writer.month, []

    def broken(self: Any, first: date, last: date) -> Any:
        read.append(first.month)
        for number, piece in enumerate(real(self, first, last)):
            if len(read) == 2 and number == 1:
                raise ConnectionError("the worker went away")
            yield piece

    monkeypatch.setattr(history_file.Writer, "month", broken)
    row = exports.create(ctx_of(db, ana), ask(fmt))
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert row.status == "running"
    job = jobs.active(db, f"export:{row.id}")
    assert job is not None and job.status == "waiting" and job.progress["through"] == "2026-01-31"
    job.next_attempt_at = datetime(2020, 1, 1, tzinfo=UTC)
    db.commit()
    jobs.reconcile(db)
    db.commit()
    assert h.run_jobs_inline(dispatched)[-1] == "completed"
    db.expire_all()
    assert read[:4] == [1, 2, 2, 3]
    made = exports.download(db, ana, row.id)[0].read_bytes()
    if fmt == "json":  # only when it was made differs
        assert json.loads(made)["plays"] == json.loads(expected)["plays"]
    else:
        assert made == expected


def test_a_long_one_makes_way_for_other_people(
    db: Session, ana: User, ben: User, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There is one slot by default: a long history lets the others' jobs run between two months, and goes on."""
    h.days(db, ana, {date(2026, 1, 5): 2, date(2026, 2, 5): 3, date(2026, 3, 5): 1})
    expected = written(db, ana, "jsonl")
    monkeypatch.setattr(jobs, "TURN_S", -1.0)
    row = exports.create(ctx_of(db, ana), ask("jsonl"))
    long = jobs.active(db, f"export:{row.id}")
    assert long is not None
    other = jobs.create(db, "validate", user_id=ben.id)  # a job that waits
    db.commit()
    assert jobs.run(long.id) == "waiting"
    db.expire_all()
    assert long.waiting_for is None and long.status == "queued"  # nobody waited for a slot: it is sent again
    assert long.progress["through"] == "2026-01-31" and row.status == "running"
    jobs.cancel(db, other)
    db.commit()
    assert jobs.run(long.id) == "completed"
    db.expire_all()
    assert exports.download(db, ana, row.id)[0].read_bytes() == expected


def test_a_large_history_takes_little_memory(db: Session, ana: User, dispatched: Any) -> None:
    song = h.song(db, "Alpha", artist="One")
    many = 60_000
    db.execute(text(
        "INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, ended_at, played_ms, duration_ms,"
        " counted, completed, skipped) SELECT gen_random_uuid(), :user, :track, 'many-' || n,"
        " timestamptz '2024-01-01' + n * interval '15 minutes', timestamptz '2024-01-01' + n * interval '15 minutes',"
        " 180000, 200000, true, true, false FROM generate_series(1, :many) n"),
        {"user": ana.id, "track": song.id, "many": many})  # fmt: skip
    db.commit()
    row = exports.create(ctx_of(db, ana), ask("jsonl"), at_once=True)
    db.commit()
    assert row.status == "queued"  # more than somebody waits for
    db.expunge_all()
    tracemalloc.start()
    started = time.monotonic()
    try:
        assert h.run_jobs_inline(dispatched) == ["completed"]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert time.monotonic() - started < 120
    assert peak < 40 * 1024 * 1024, f"{peak / 1024 / 1024:.0f} MB"
    made = exports.download(db, db.get_one(User, ana.id), row.id)[0]
    with made.open("rb") as file:
        assert sum(1 for _ in file) == many


# --- Sonara Migration reads it again --------------------------------------------------------------------------------------------


def bring_in(db: Session, user: User, name: str, raw: bytes) -> tuple[MigrationSource, MigrationJob]:
    """Upload the file, connect it as a source and import it, as the Migration center does."""
    upload = uploads.receive(db, user, name, io.BytesIO(raw))
    db.commit()
    source = sources.create(db, user, adapter="sonara_history", name="History", upload_ids=[upload.id])
    plan = plans.create(db, user, source_id=source.id, categories={"history": {"enabled": True}})
    job = migration.create_job(db, plan, user, kind="import")
    db.commit()
    assert migration.run(job.id, worker_id="test") == "ready"
    db.expire_all()
    migration.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
    db.commit()
    outcome = migration.run(job.id, worker_id="test")
    db.expire_all()
    assert outcome == "completed", (outcome, job.error)
    return source, job


def plays_of(db: Session, user: User) -> list[tuple[Any, ...]]:
    event = ListeningEvent
    stmt = select(event).where(event.user_id == user.id).order_by(event.started_at)
    return [(e.track_id, e.started_at, e.time_precision or "second", e.played_ms if e.duration_source != "unknown" else None,
             e.counted, e.completed, e.skipped) for e in db.scalars(stmt)]  # fmt: skip


@pytest.mark.parametrize("fmt", ["jsonl", "json", "csv"])
def test_a_history_moves_to_another_account_and_back(db: Session, ana: User, ben: User, fmt: str) -> None:
    alpha, beta = (
        h.song(db, title, artist="One; Two, Inc.", duration_ms=200_000, file=True)
        for title in ("=Alpha", 'Beta, "b"')
    )
    alpha.isrc, beta.isrc = ISRC, "GBAYE9400124"
    db.commit()
    device, imports = h.make_device(db, ana, "Phone"), h.make_source(db, ana)
    h.listen(
        db, ana,
        Listen(alpha, datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC), 190_000, more={"device_id": device.id}),
        Listen(alpha, datetime(2026, 1, 1, 12, 4, tzinfo=UTC), 5_000),
        Listen(beta, date(2020, 5, 4), None, source=imports),
        Listen(beta, datetime(2026, 2, 1, 12, 0, tzinfo=UTC), 100_000),
    )  # fmt: skip
    raw = written(db, ana, fmt)
    source, _ = bring_in(db, ben, f"history.{fmt}", raw)
    assert plays_of(db, ben) == plays_of(db, ana)  # the same plays, with what wasn't known still unknown
    assert db.scalar(select(ListeningEvent.device_label).where(
        ListeningEvent.user_id == ben.id, ListeningEvent.device_label.is_not(None))) == "Phone"  # fmt: skip
    theirs = {s.source_event_id for s in db.scalars(select(ListeningEventSource).where(ListeningEventSource.source_id == source.id))}  # fmt: skip
    assert theirs == {p["id"] for p in lines(written(db, ana))}

    # what Ben exports says where each play was recorded, and Ana's own plays don't double when the file comes back
    back = written(db, ben, fmt)
    if fmt == "jsonl":
        assert {p["id"] for p in lines(back)} == theirs
        assert {p["origin"] for p in lines(back)} == {"import"}
    before = plays_of(db, ana)
    bring_in(db, ana, f"back.{fmt}", back)
    assert plays_of(db, ana) == before
    bring_in(db, ben, f"again.{fmt}", raw)  # the same file twice
    assert len(plays_of(db, ben)) == 4


def test_the_example_in_the_documentation_can_be_read(db: Session, ana: User) -> None:
    """``docs/API.md`` shows a line of a history: it is one."""
    docs = (Path(__file__).resolve().parents[3] / "docs" / "API.md").read_text(encoding="utf-8")
    start = docs.index('{"v":1,"id":')
    line = docs[start : docs.index("\n", start)]
    assert tuple(json.loads(line)) == history_file.FIELDS
    bring_in(db, ana, "history.jsonl", line.encode())
    assert (
        db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == ana.id))
        == 1
    )
    assert db.scalar(select(func.count()).select_from(Track)) == 0  # nothing is made up in the library
