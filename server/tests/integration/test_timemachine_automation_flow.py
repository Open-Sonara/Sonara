"""Sonara Time Machine in Sonara Flow (Phase 41, builder BA; decisions §12): the eleven conditions and eleven actions in
the catalogue (personal workflows only, ``library.stream``), what each checks or does against the owner's listening
history in their time zone, jobs a step waits for (and that keep the step's origin for Flow's recursion limits), the
wishlist actions that never download, and the opt-in notification action. Other builders' functions (soundtracks,
forgotten favorites, eras, chapters, equivalents, Rewind, comparisons) are faked here;
``test_timemachine_automation_merge.py`` calls the real ones once they're merged."""

from __future__ import annotations

import types
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    FlowStep,
    Notification,
    TimeMachineChapter,
    TimeMachineEra,
    TimeMachineForgotten,
    TimeMachineJob,
    TimeMachineMemory,
    TimeMachineMix,
    TimeMachineMixSnapshot,
    TimeMachineRef,
    User,
    WishlistItem,
)
from sonara.services.flow import engine
from sonara.services.timemachine import (
    chapters,
    compare,
    eras,
    forgotten,
    identity,
    items,
    jobs,
    keys,
    mixes,
    rewind,
)
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, dry_run, one_action
from tests.integration.flow_helpers import create, drain, execution, run, steps
from tests.timemachine_helpers import (
    WEST,
    Play,
    make_external,
    make_track,
    seed_events,
    set_prefs,
    set_timezone,
)

pytestmark = pytest.mark.integration
API = "/api/v1"
FLOW = f"{API}/flow"
CONDITIONS = {"has_data", "play_threshold", "not_played_recently", "recording_available", "has_equivalent",
              "era_matches", "chapter_matches", "period_older_than", "coverage_meets", "notifications_allowed",
              "artist_played"}  # fmt: skip
ACTIONS = {"generate_soundtrack", "on_this_day", "discover_forgotten", "random_mix", "create_playlist", "rewind",
           "memory_reminder", "add_to_wishlist", "request_discovery", "compare", "notify"}  # fmt: skip


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(admin: ApiClient, db: Session) -> dict[str, Any]:
    """The admin (a person, in Los Angeles) with 12 plays of a song ten years ago, one 30 days ago, another song
    yesterday and an unmatched play known by its title and artist."""
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    set_timezone(db, user, WEST)
    today = utcnow().astimezone(ZoneInfo(WEST)).date()
    old = today.replace(year=today.year - 10, day=10)
    song = make_track(db, "Teardrop", artist="Massive Attack")
    other = make_track(db, "Roads", artist="Portishead")
    noon = lambda d: datetime(d.year, d.month, d.day, 20, tzinfo=UTC)  # noqa: E731  (13:00 in Los Angeles)
    seed_events(db, user, [*(Play(noon(old + timedelta(days=i)), song) for i in range(12)),
                           Play(noon(today - timedelta(days=30)), song), Play(noon(today - timedelta(days=1)), other),
                           Play(noon(old), None, title="Lost Song", artist="Gone Band")])  # fmt: skip
    return {"user": user, "song": song, "other": other, "today": today, "old": old,
            "lost": keys.snapshot_key("Lost Song", "Gone Band")}  # fmt: skip


def act(api: ApiClient, dispatched: list[Any], which: str, /, **config: Any) -> dict[str, Any]:
    kind = "condition" if which in CONDITIONS else "action"
    return one_action(api, dispatched, f"{kind}.timemachine.{which}", **config)


def check(api: ApiClient, dispatched: list[Any], which: str, /, **config: Any) -> dict[str, Any]:
    step = act(api, dispatched, which, **config)
    assert step["state"] == "completed", step
    return step["output"]  # type: ignore[no-any-return]


def failed(api: ApiClient, dispatched: list[Any], which: str, /, **config: Any) -> str:
    step = act(api, dispatched, which, **config)
    assert step["state"] == "failed", step
    return str(step["error"]["code"])


def unpublishable(api: ApiClient, type_name: str, **config: Any) -> list[tuple[str, str]]:
    """The problems that keep a workflow with this one node from being published."""
    r = api.post(f"{FLOW}/workflows", json={"name": "Check", "scope": "personal",
                                            "graph": action_graph(type_name, **config)})  # fmt: skip
    assert r.status_code == 201, r.text
    published = api.post(f"{FLOW}/workflows/{r.json()['id']}/publish")
    assert published.status_code == 422, published.text
    return [(e["field"], e["message"]) for e in published.json()["error"]["details"]["errors"]]


def expire_waits(execution_id: str) -> None:
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(execution_id),
                                          FlowStep.state == "waiting", FlowStep.wake_at.isnot(None))
                   .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip


# --- the catalogue --------------------------------------------------------------------------------------------------


def test_the_catalogue_lists_personal_time_machine_nodes(admin: ApiClient) -> None:
    nodes = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    ours = {
        t: n for t, n in nodes.items() if t.split(".")[0] in ("condition", "action") and ".timemachine." in t
    }
    assert {t.split(".")[-1] for t in ours if t.startswith("condition.")} == CONDITIONS
    assert {t.split(".")[-1] for t in ours if t.startswith("action.")} == ACTIONS
    for spec in ours.values():
        assert spec["group"] == "Time Machine" and spec["scopes"] == ["personal"], spec["type"]
        assert spec["permission"] == "library.stream" and spec["available"] is True
    for name in CONDITIONS:
        spec = ours[f"condition.timemachine.{name}"]
        assert [p["id"] for p in spec["outputs"]] == ["true", "false"] and spec["dry_run"] == "safe"
    for name in ACTIONS:
        assert ours[f"action.timemachine.{name}"]["dry_run"] == "simulated"
    assert "timemachine.historical_mix_generated" in ours["action.timemachine.generate_soundtrack"]["emits"]
    # the triggers are the foundation's: one per Time Machine event
    assert "trigger.timemachine.history_import_completed" in nodes


def test_system_workflows_cant_use_them(admin: ApiClient) -> None:
    r = admin.post(f"{FLOW}/workflows", json={"name": "Everyone's memories", "scope": "system",
                                              "graph": action_graph("action.timemachine.notify", title="Hi")})  # fmt: skip
    assert r.status_code == 201, r.text
    published = admin.post(f"{FLOW}/workflows/{r.json()['id']}/publish")
    assert published.status_code == 422 and "can't be used in a system workflow" in published.text


# --- conditions -----------------------------------------------------------------------------------------------------


def test_history_conditions_read_the_owners_history(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any]
) -> None:
    song, old, today = f"t:{ana['song'].id}", ana["old"], ana["today"]
    # has data for a period
    assert check(admin, dispatched, "has_data", period=f"year:{old.year - 5}")["result"] is False
    out = check(admin, dispatched, "has_data", period=f"month:{old:%Y-%m}", at_least="partial")
    # the song's 12 plays and the unmatched one
    assert out["result"] is True and out["state"] in ("partial", "sufficient") and out["plays"] == 13
    # play threshold: all time, in a period; a track id works too
    assert check(admin, dispatched, "play_threshold", recording=song, threshold=12)["plays"] == 13
    assert (
        check(admin, dispatched, "play_threshold", recording=str(ana["song"].id), threshold=12)["result"]
        is True
    )
    assert check(admin, dispatched, "play_threshold", recording=song, threshold=12,
                 period=f"year:{old.year}")["result"] is False  # fmt: skip
    # an artist's plays (as credited), all time or in a period; an unknown artist has none
    artist = str(ana["song"].artist_links[0].artist_id)
    assert check(admin, dispatched, "artist_played", artist=artist, threshold=12) == {
        "result": True,
        "plays": 13,
    }
    assert check(admin, dispatched, "artist_played", artist=artist, threshold=12,
                 period=f"year:{old.year}") == {"result": False, "plays": 12}  # fmt: skip
    assert check(admin, dispatched, "artist_played", artist=str(uuid.uuid4()), threshold=0)["plays"] == 0
    assert (
        failed(admin, dispatched, "artist_played", artist="Massive Attack", threshold=1) == "config_invalid"
    )
    # not played in N days (yesterday's play of another song keeps the window known)
    out = check(admin, dispatched, "not_played_recently", recording=song, days=20)
    assert out == {"result": True, "last_played_on": (today - timedelta(days=30)).isoformat(), "known": True}
    assert check(admin, dispatched, "not_played_recently", recording=song, days=60)["result"] is False
    # available now: the library track, not a recording known only by its title and artist
    assert check(admin, dispatched, "recording_available", recording=song) == {
        "result": True, "track_id": str(ana["song"].id)}  # fmt: skip
    assert check(admin, dispatched, "recording_available", recording=ana["lost"])["result"] is False
    # how old a period is, how well the history covers it
    assert check(admin, dispatched, "period_older_than", period="ago:10y", years=5)["result"] is True
    assert (
        check(admin, dispatched, "period_older_than", period=f"year:{today.year}", years=1)["result"] is False
    )
    span = f"range:{old.isoformat()}..{(old + timedelta(days=11)).isoformat()}"
    out = check(admin, dispatched, "coverage_meets", period=span, min_percent=100, min_plays=13)
    assert out["result"] is True and out["percent"] == 100.0 and out["plays"] == 13
    assert (
        check(admin, dispatched, "coverage_meets", period=span, min_percent=100, min_plays=14)["result"]
        is False
    )
    # bad input fails the step without retries
    assert failed(admin, dispatched, "play_threshold", recording="Teardrop", threshold=1) == "config_invalid"
    assert unpublishable(admin, "condition.timemachine.has_data", period="yesterday") == [
        ("period", "yesterday: unknown period 'yesterday'")
    ]  # checked when the workflow is published
    assert failed(admin, dispatched, "has_data", period="{{trigger.input}}") == "config_invalid"  # empty
    # Time Machine off for the owner
    set_prefs(db, ana["user"], enabled=False)
    assert failed(admin, dispatched, "has_data", period="ago:1y") == "timemachine_disabled"
    assert check(admin, dispatched, "notifications_allowed")["result"] is False


def test_eras_chapters_equivalents_and_notifications(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    user, old, today = ana["user"], ana["old"], ana["today"]
    era = TimeMachineEra(
        user_id=user.id, start_day=old, end_day=old + timedelta(days=90), title="Trip-hop era"
    )
    hidden = TimeMachineEra(user_id=user.id, start_day=old + timedelta(days=200), end_day=old + timedelta(days=300),
                            title="Hidden", status="hidden")  # fmt: skip
    chapter = TimeMachineChapter(user_id=user.id, title="New city", start_day=today - timedelta(days=100))
    db.add_all([era, hidden, chapter])
    db.commit()
    day = (old + timedelta(days=5)).isoformat()
    assert check(admin, dispatched, "era_matches", date=day) == {"result": True, "era_id": str(era.id)}
    assert (
        check(admin, dispatched, "era_matches", date=(old + timedelta(days=250)).isoformat())["result"]
        is False
    )
    # a chosen era goes through BE's eras.get_era (NotFound for anyone else's)
    monkeypatch.setattr(eras, "get_era", lambda db_, user_, era_id: db_.get(TimeMachineEra, era_id))
    assert check(admin, dispatched, "era_matches", era_id=str(era.id), date=day)["result"] is True
    assert check(admin, dispatched, "era_matches", era_id=str(hidden.id),
                 date=(old + timedelta(days=250)).isoformat())["result"] is False  # fmt: skip
    # an ongoing chapter runs to today (the owner's today)
    assert check(admin, dispatched, "chapter_matches") == {"result": True, "chapter_id": str(chapter.id)}
    assert check(admin, dispatched, "chapter_matches", date=day)["result"] is False
    monkeypatch.setattr(
        chapters, "get_chapter", lambda db_, user_, chapter_id: db_.get(TimeMachineChapter, chapter_id)
    )
    assert check(admin, dispatched, "chapter_matches", chapter_id=str(chapter.id))["result"] is True
    # equivalents through BM's identity.resolve, in the mode chosen
    seen: list[str | None] = []

    def resolve(db_: Session, user_: User, wanted: list[str], *, mode: str | None = None) -> dict[str, Any]:
        seen.append(mode)
        return {k: items.Substitution(mode, ana["other"].id, "same recording") if k.startswith("t:") else None
                for k in wanted}  # fmt: skip

    monkeypatch.setattr(identity, "resolve", resolve)
    assert check(admin, dispatched, "has_equivalent", recording=f"t:{ana['song'].id}", mode="related_approved") == {
        "result": True, "track_id": str(ana["other"].id), "mode": "related_approved"}  # fmt: skip
    assert check(admin, dispatched, "has_equivalent", recording=ana["lost"])["result"] is False
    assert seen == ["related_approved", "equivalent"]
    # notifications: off until the person turns them on
    assert check(admin, dispatched, "notifications_allowed")["result"] is False
    set_prefs(db, user, notifications=True)
    assert check(admin, dispatched, "notifications_allowed")["result"] is True


def test_a_feature_that_isnt_available_fails_cleanly(
    admin: ApiClient, dispatched: list[Any], ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("not here")

    monkeypatch.setattr(identity, "resolve", missing)
    assert failed(admin, dispatched, "has_equivalent", recording=ana["lost"]) == "unavailable"


# --- soundtracks ----------------------------------------------------------------------------------------------------


class FakeMixes:
    def __init__(self, *, as_job: bool = False) -> None:
        self.configs: list[dict[str, Any]] = []
        self.saved: list[tuple[uuid.UUID, str | None]] = []
        self.as_job = as_job
        self.job_id: uuid.UUID | None = None

    def snapshot(self, db: Session, user: User, config: dict[str, Any]) -> TimeMachineMixSnapshot:
        mix = TimeMachineMix(user_id=user.id, name="A soundtrack", strategy=config["strategy"], config=config,
                             seed=1, period=config.get("periods", []), origin="flow")  # fmt: skip
        db.add(mix)
        db.flush()
        snap = TimeMachineMixSnapshot(mix_id=mix.id, user_id=user.id, number=1, config=config, seed=1, data_version=0,
                                      coverage={}, counts={"entries": 3, "references": 1, "label": "x"})  # fmt: skip
        db.add(snap)
        db.flush()
        return snap

    def generate(self, db: Session, user: User, config: dict[str, Any], *, mix_id: Any = None,
                 origin: str = "user") -> Any:  # fmt: skip
        assert origin == "flow"
        self.configs.append(config)
        if self.as_job:
            job = jobs.create(db, "mix", user_id=user.id, job_key=f"mix:{user.id}:{len(self.configs)}",
                              origin="flow", params={"config": config})  # fmt: skip
            self.job_id = job.id
            return job
        return self.snapshot(db, user, config)

    def save_playlist(self, db: Session, user: User, snapshot_id: uuid.UUID, *, name: str | None = None
                      ) -> dict[str, Any]:  # fmt: skip
        snap = db.get(TimeMachineMixSnapshot, snapshot_id)
        assert snap is not None and snap.user_id == user.id
        self.saved.append((snapshot_id, name))
        return {"playlist_id": uuid.UUID(int=len(self.saved)), "added": 3, "unmatched": 1, "skipped": 0}


def test_soundtracks_inline_and_saved(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMixes()
    monkeypatch.setattr(mixes, "generate", fake.generate)
    monkeypatch.setattr(mixes, "save_playlist", fake.save_playlist)
    out = check(admin, dispatched, "generate_soundtrack", strategy="forgotten_favorites", periods="year:2015, ago:5y",
                max_tracks=30, save=True, name="Then")  # fmt: skip
    assert fake.configs[-1] == {
        "strategy": "forgotten_favorites",
        "periods": ["year:2015", "ago:5y"],
        "max_tracks": 30,
    }
    assert (
        out["job_id"] is None and out["status"] == "completed" and out["playlist_id"] == str(uuid.UUID(int=1))
    )
    assert out["counts"] == {
        "entries": 3,
        "references": 1,
        "added": 3,
        "unmatched": 1,
        "skipped": 0,
    }  # numbers only
    assert fake.saved == [(uuid.UUID(out["snapshot_id"]), "Then")]
    # On This Day uses the owner's today; a random mix a random month (the same seed, the same month)
    out = check(admin, dispatched, "on_this_day", max_tracks=20)
    assert fake.configs[-1] == {"strategy": "on_this_day", "periods": [f"day:{ana['today'].isoformat()}"],
                                "max_tracks": 20}  # fmt: skip
    assert out["playlist_id"] is None
    check(admin, dispatched, "random_mix", seed=42)
    assert fake.configs[-1] == {"strategy": "representative", "periods": ["random:42"], "max_tracks": 50}
    check(admin, dispatched, "random_mix", strategy="deep_cuts")
    assert fake.configs[-1]["periods"] == ["random"]
    assert unpublishable(admin, "action.timemachine.random_mix", strategy="artist_journey") == [
        ("strategy", "“Strategy” must be one of the listed choices.")]  # fmt: skip
    # an artist's journey: the artist, and periods only when given
    artist = str(ana["song"].artist_links[0].artist_id)
    check(admin, dispatched, "generate_soundtrack", strategy="artist_journey", artist=artist, periods="")
    assert fake.configs[-1] == {"strategy": "artist_journey", "artist_id": artist, "max_tracks": 50}
    check(
        admin,
        dispatched,
        "generate_soundtrack",
        strategy="artist_journey",
        artist=artist,
        periods="last-year",
    )
    assert fake.configs[-1]["periods"] == [f"year:{ana['today'].year - 1}"]
    assert (
        failed(admin, dispatched, "generate_soundtrack", strategy="artist_journey", periods="")
        == "config_invalid"
    )
    assert unpublishable(admin, "action.timemachine.generate_soundtrack", strategy="most_played", periods="") == [
        ("periods", "Give one or more periods, like ago:10y or year:2015.")]  # fmt: skip
    # save a generated soundtrack later
    snapshot_id = out["snapshot_id"]
    assert check(admin, dispatched, "create_playlist", snapshot_id=snapshot_id) == {
        "playlist_id": str(uuid.UUID(int=2)), "added": 3, "unmatched": 1, "skipped": 0}  # fmt: skip
    assert failed(admin, dispatched, "create_playlist", snapshot_id=str(uuid.uuid4())) == "not_found"
    assert unpublishable(admin, "action.timemachine.generate_soundtrack", strategy="custom", periods="ago:1y") == [
        ("strategy", "“Strategy” must be one of the listed choices.")]  # fmt: skip
    # a test run says what it would do and generates nothing
    before = len(fake.configs)
    sim = dry_run(admin, dispatched, "action.timemachine.generate_soundtrack", strategy="most_played",
                  periods="ago:10y", save=True)  # fmt: skip
    assert sim["state"] == "completed" and sim["simulated"] is True
    assert (
        sim["output"]["would"] == "Generate a most played soundtrack of “ago:10y” and save it as a playlist"
    )
    assert len(fake.configs) == before


def test_a_large_soundtrack_is_a_job_the_step_waits_for(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMixes(as_job=True)
    monkeypatch.setattr(mixes, "generate", fake.generate)
    monkeypatch.setattr(mixes, "save_playlist", fake.save_playlist)
    # without waiting: the job's id at once
    out = check(admin, dispatched, "generate_soundtrack", periods="ago:10y")
    assert out["status"] == "queued" and out["job_id"] == str(fake.job_id) and out["snapshot_id"] is None
    # saving waits for the job, which keeps the step's origin (Flow's recursion limits follow it)
    wf = create(admin, action_graph("action.timemachine.generate_soundtrack", periods="ago:10y", save=True))
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting" and steps(ex)["act"]["state"] == "waiting"
    job = db.get(TimeMachineJob, fake.job_id)
    assert job is not None and job.params["_flow_origin"]["workflow_id"] == wf["id"]
    r = admin.get(f"{API}/timemachine/jobs/{job.id}")
    assert r.status_code == 200 and "_flow_origin" not in r.json()["params"]  # kept on the server
    expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    assert execution(admin, ex["id"])["state"] == "waiting"  # still queued: waits again
    snap = fake.snapshot(db, ana["user"], {"strategy": "most_played", "periods": ["ago:10y"]})
    db.execute(update(TimeMachineJob).where(TimeMachineJob.id == job.id)
               .values(status="completed", result={"snapshot_id": str(snap.id)}, finished_at=utcnow()))  # fmt: skip
    db.commit()
    expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed", ex
    out = steps(ex)["act"]["output"]
    assert (
        out["job_id"] == str(job.id) and out["snapshot_id"] == str(snap.id) and out["playlist_id"] is not None
    )
    # a failed job fails the step
    wf = create(admin, action_graph("action.timemachine.generate_soundtrack", periods="ago:10y", wait=True))
    ex = run(admin, wf["id"], dispatched)
    db.execute(update(TimeMachineJob).where(TimeMachineJob.id == fake.job_id)
               .values(status="failed", error="Not enough history.", finished_at=utcnow()))  # fmt: skip
    db.commit()
    expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "failed" and steps(ex)["act"]["error"]["code"] == "job_failed"


def test_forgotten_favorites_rewind_and_comparisons(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = ana["user"]
    out = check(admin, dispatched, "discover_forgotten")
    job = db.get(TimeMachineJob, uuid.UUID(out["job_id"]))
    assert job is not None and job.kind == "forgotten" and job.job_key == f"forgotten:{user.id}"
    assert job.origin == "flow" and out["candidates"] == []
    # waiting for it lists the candidates (ids and keys only)
    row = TimeMachineForgotten(user_id=user.id, recording_key=f"t:{ana['song'].id}", track_id=ana["song"].id,
                               title="Teardrop", artist="Massive Attack")  # fmt: skip
    db.add(row)
    db.commit()
    monkeypatch.setattr(forgotten, "candidates", lambda db_, user_, *, limit=50, state=None: [row][:limit])
    wf = create(admin, action_graph("action.timemachine.discover_forgotten", wait=True, limit=5))
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting"
    db.execute(update(TimeMachineJob).where(TimeMachineJob.id == job.id)
               .values(status="completed", result={"candidates": 1}, finished_at=utcnow()))  # fmt: skip
    db.commit()
    expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    out = steps(execution(admin, ex["id"]))["act"]["output"]
    assert out["count"] == 1 and out["candidates"] == [
        {"forgotten_id": str(row.id), "recording_key": f"t:{ana['song'].id}", "track_id": str(ana["song"].id)}
    ]
    assert "Teardrop" not in str(out)
    # a retrospective Rewind is saved with a label (the period's name by default)
    saved: list[tuple[str, str]] = []

    def save(db_: Session, user_: User, period: Any, label: str, *, replace_id: Any = None,
             confirm_replace: bool = False) -> Any:  # fmt: skip
        assert replace_id is None and confirm_replace is False  # never replaces a saved Rewind
        saved.append((period.spec, label))
        return types.SimpleNamespace(id=uuid.UUID(int=99))

    monkeypatch.setattr(rewind, "save", save)
    year = ana["old"].year
    assert check(admin, dispatched, "rewind", period=f"year:{year}") == {
        "report_id": str(uuid.UUID(int=99)), "start_day": f"{year}-01-01", "end_day": f"{year}-12-31"}  # fmt: skip
    check(admin, dispatched, "rewind", period=f"season:{year}-summer", name="That summer")
    # "last-year" is the year before the owner's local today (Los Angeles), not the UTC one
    check(admin, dispatched, "rewind", period="last-year")
    last_year = utcnow().astimezone(ZoneInfo(WEST)).year - 1
    assert saved == [(f"year:{year}", str(year)), (f"season:{year}-summer", "That summer"),
                     (f"year:{last_year}", str(last_year))]  # fmt: skip
    # comparisons: two to six periods
    compared: list[tuple[list[str], Any]] = []

    def fake_compare(db_: Session, user_: User, periods: list[Any], dimensions: Any = None) -> dict[str, Any]:
        compared.append(([p.spec for p in periods], dimensions))
        return {"id": uuid.UUID(int=5), "artists": ["names stay out of the output"]}

    monkeypatch.setattr(compare, "compare", fake_compare)
    out = check(admin, dispatched, "compare", periods=f"year:{year}, ago:1y", dimensions="artists, genres")
    assert out == {"comparison_id": str(uuid.UUID(int=5)), "periods": [f"year:{year}", "ago:1y"]}
    assert compared == [([f"year:{year}", "ago:1y"], ["artists", "genres"])]
    today = utcnow().astimezone(ZoneInfo(WEST)).date()
    month = today.replace(day=1) - timedelta(days=1)
    out = check(admin, dispatched, "compare", periods="last-month, last-year")
    assert out["periods"] == [f"month:{month:%Y-%m}", f"year:{today.year - 1}"]
    assert unpublishable(admin, "action.timemachine.compare", periods="last-decade, ago:1y")
    assert failed(admin, dispatched, "compare", periods="ago:1y") == "config_invalid"


# --- memories, the wishlist, notifications --------------------------------------------------------------------------


def test_memory_reminders(admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any]) -> None:
    today, song = ana["today"], f"t:{ana['song'].id}"
    out = check(admin, dispatched, "memory_reminder", title="Concert night", note="With friends", about="2016-06-10",
                recording=song, remind_after_days=30)  # fmt: skip
    memory = db.get(TimeMachineMemory, uuid.UUID(out["memory_id"]))
    assert memory is not None and memory.user_id == ana["user"].id
    assert memory.remind_on == today + timedelta(days=30) and out["remind_on"] == memory.remind_on.isoformat()
    assert (memory.title, memory.note, memory.date_start, memory.date_precision) == (
        "Concert night", "With friends", date(2016, 6, 10), "day")  # fmt: skip
    [ref] = db.scalars(select(TimeMachineRef).where(TimeMachineRef.owner_id == memory.id))
    assert (ref.owner_kind, ref.ref_kind, ref.ref_key) == ("memory", "recording", song)
    assert (
        check(admin, dispatched, "memory_reminder", note="Listen again", remind_on=today.isoformat())[
            "remind_on"
        ]
        == today.isoformat()
    )
    yesterday = (today - timedelta(days=1)).isoformat()
    assert failed(admin, dispatched, "memory_reminder", title="Late", remind_on=yesterday) == "config_invalid"
    # like the memories API: a memory needs a title, a note or a recording (a date alone isn't one)
    assert failed(admin, dispatched, "memory_reminder", about="2016-06-10") == "config_invalid"


def test_wishlist_actions_never_download(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any]
) -> None:
    lost = ana["lost"]
    out = check(admin, dispatched, "add_to_wishlist", recording=lost)
    assert out["created"] is True
    item = db.get(WishlistItem, uuid.UUID(out["item_id"]))
    assert item is not None and (item.title, item.artists) == ("Lost Song", ["Gone Band"])
    assert check(admin, dispatched, "add_to_wishlist", recording=lost) == {
        "item_id": str(item.id), "status": item.status, "created": False}  # fmt: skip
    # a reference recording goes on by its id
    ext = make_external(db, "Glory Box", ["Portishead"])
    out = check(admin, dispatched, "add_to_wishlist", recording=f"x:{ext.id}")
    assert db.get(WishlistItem, uuid.UUID(out["item_id"])).recording_id == ext.id  # type: ignore[union-attr]
    # a track that plays isn't missing
    assert failed(admin, dispatched, "add_to_wishlist", recording=f"t:{ana['song'].id}") == "conflict"
    # looking for it: the wishlist's search, nothing acquired
    dispatched.clear()
    out = check(admin, dispatched, "request_discovery", recording=lost)
    assert out == {"item_id": str(item.id), "status": "searching", "searching": True}
    assert [name for name, _ in dispatched if not name.startswith("flow.")] == ["wishlist.find_source"]
    dispatched.clear()
    assert check(admin, dispatched, "request_discovery", recording=lost) == out  # already searching
    assert not [name for name, _ in dispatched if not name.startswith("flow.")]
    # a closed entry: nothing to start
    db.execute(update(WishlistItem).where(WishlistItem.id == item.id).values(status="added"))
    db.commit()
    assert check(admin, dispatched, "request_discovery", recording=lost) == {
        "item_id": str(item.id), "status": "added", "searching": False}  # fmt: skip


def test_the_notification_action_is_opt_in_and_once_per_period(
    admin: ApiClient, db: Session, dispatched: list[Any], ana: dict[str, Any]
) -> None:
    user = ana["user"]
    config = {"title": "Memories from {{now}}", "message": "Open Time Machine", "once_per": "day"}
    out = check(admin, dispatched, "notify", **config)
    assert out == {"status": "off", "notification_id": None, "due_at": None}
    set_prefs(db, user, notifications=True)
    wf = create(admin, action_graph("action.timemachine.notify", **config))
    first = steps(run(admin, wf["id"], dispatched))["act"]["output"]
    assert first["status"] == "sent"
    again = steps(run(admin, wf["id"], dispatched))["act"]["output"]
    assert again["status"] == "duplicate"  # once a day per workflow and key
    note = db.get(Notification, uuid.UUID(first["notification_id"]))
    assert note is not None and note.category == "timemachine"
    assert note.data == {
        "workflow_id": wf["id"],
        "event": "flow",
    }  # never data.kind "flow" (the web's Flow route)
    # every run, up to the daily limit for workflows
    wf = create(admin, action_graph("action.timemachine.notify", title="Each", once_per="run"))
    assert steps(run(admin, wf["id"], dispatched))["act"]["output"]["status"] == "sent"
    sim = dry_run(admin, dispatched, "action.timemachine.notify", title="Test")
    assert sim["simulated"] is True and sim["output"]["would"] == "Send the Time Machine notification “Test”"
