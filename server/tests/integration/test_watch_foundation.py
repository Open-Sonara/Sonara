"""Sonara Watch (Phase 37) foundation with a database: preferences and their routes, the routes' permissions and
``not_supported`` answers until built, the shared writers (change events, date history), the caps, history rows
about a release, retention, re-keying on merges, the scheduled passes, and migration 0069 on existing data (backfills
on upgrade, the reverse on downgrade)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    CollectionHistory,
    CollectionProfile,
    Composition,
    FollowedArtist,
    MonitoringProviderUsage,
    MonitoringTarget,
    ReleaseDateHistory,
    ReleaseGroup,
    User,
    WatchCalendarFeed,
    WatchInboxState,
    WatchNotificationLedger,
)
from sonara.services.collections import merges
from sonara.services.watch import changes, cleanup, clock, history, usage
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _group(db: Session, title: str, date_value: str | None = None) -> ReleaseGroup:
    group = ReleaseGroup(title=title, title_key=title.lower(), first_release_date=date_value)
    db.add(group)
    db.flush()
    return group


def _target(db: Session, user: User, kind: str, external_id: str, **kw: Any) -> MonitoringTarget:
    provider = kw.pop("provider", "musicbrainz")
    ref_kind = kw.pop(
        "ref_kind", {"label": "label", "composition": "work", "search": "search"}.get(kind, kind)
    )
    target = MonitoringTarget(user_id=user.id, kind=kind, ref_provider=provider, ref_kind=ref_kind,
                              ref_external_id=external_id, name=kw.pop("name", external_id), **kw)  # fmt: skip
    db.add(target)
    db.flush()
    return target


# --- preferences and routes ---------------------------------------------------------------------------------------


def test_preferences_round_trip_and_stay_server_managed(app: Any, client: TestClient, db: Session) -> None:
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    owner = _user(db)
    theirs = CollectionProfile(name="Admin's", scope="personal", owner_id=owner.id, settings={})
    official = CollectionProfile(name="Official", scope="system", settings={}, official_key="test")
    db.add_all([theirs, official])
    db.commit()
    raw, sam = _as(app, "sam")
    try:
        got = sam.get(f"{API}/watch/preferences").json()
        assert (
            got["default_sort"] == "chronological"
            and got["regions"] == []
            and got["radar"]["enabled"] is False
        )
        r = sam.put(f"{API}/watch/preferences", json={"regions": ["de", "us"], "reminder_offsets": [1, 7],
                                                      "quiet_hours": {"enabled": True, "start": "23:00",
                                                                      "end": "07:00"}})  # fmt: skip
        assert r.status_code == 200, r.text
        assert r.json()["regions"] == ["DE", "US"] and r.json()["reminder_offsets"] == [7, 1]
        # fields left out keep their value; nested objects are replaced as a whole
        r = sam.put(f"{API}/watch/preferences", json={"personalization": False})
        assert r.json()["regions"] == ["DE", "US"] and r.json()["personalization"] is False
        r = sam.put(f"{API}/watch/preferences", json={"regions": ["Germany"]})
        assert r.status_code == 422 and "regions" in str(r.json())
        r = sam.put(f"{API}/watch/preferences", json={"radar": {"size": 3}})
        assert r.status_code == 422
        # someone else's profile can't be your default; an official one can
        r = sam.put(f"{API}/watch/preferences", json={"default_profile_id": str(theirs.id)})
        assert r.status_code == 422 and "default_profile_id" in str(r.json())
        r = sam.put(f"{API}/watch/preferences", json={"default_profile_id": str(official.id)})
        assert r.status_code == 200 and r.json()["default_profile_id"] == str(official.id)
        # PUT /me/preferences keeps the watch key (a stale copy can't clobber it)
        prefs = sam.get(f"{API}/me/preferences").json()
        sam.put(f"{API}/me/preferences", json={**prefs, "preferences": {"watch": {"regions": ["FR"]}}})
        assert sam.get(f"{API}/watch/preferences").json()["regions"] == ["DE", "US"]
    finally:
        raw.__exit__(None, None, None)


def test_routes_enforce_permissions_and_answer_not_supported_until_built(app: Any, client: TestClient,
                                                                          db: Session) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    _person(admin, "kid", "restricted")
    group = _group(db, "Album", "2030-01-01")
    db.commit()
    raw, kid = _as(app, "kid")
    try:
        # monitoring needs collections.use; provider usage needs acquisition.manage
        for path in ("/watch/targets", "/watch/target-kinds", "/watch/providers", "/watch/provider-usage",
                     "/watch/enrollment/candidates"):  # fmt: skip
            assert kid.get(f"{API}{path}").status_code == 403, path
        assert kid.post(f"{API}/watch/releases/{group.id}/monitor", json={}).status_code == 403
        # personal views need library.stream only
        assert kid.get(f"{API}/watch/preferences").status_code == 200
    finally:
        raw.__exit__(None, None, None)
    raw, sam = _as(app, "sam")
    try:
        assert sam.get(f"{API}/watch/provider-usage").status_code == 403
        # Routes over stubs, by owner. Each builder deletes its own line once its routes work (one line per area, so
        # the parallel branches don't conflict); the integrator removes this check when the list is empty.
        not_built: dict[str, list[tuple[str, str, dict[str, Any] | None]]] = {
            "WX": [("GET", "/watch/overview", None), ("GET", "/watch/activity", None)],
            "WR": [("GET", "/watch/releases", None), ("GET", f"/watch/releases/{group.id}", None), ("GET", f"/watch/releases/{group.id}/history", None)],
            "WS": [("GET", "/watch/targets", None), ("POST", "/watch/targets", {"kind": "label", "subject": {"musicbrainz_label_id": str(uuid.uuid4())}})],
            "WM": [("GET", "/watch/videos", None), ("GET", "/watch/playlists/external", None)],
            "WN": [("GET", "/watch/upcoming", None), ("GET", "/watch/calendar?start=2026-01-01&end=2026-01-31", None), ("GET", "/watch/reminders", None), ("GET", "/watch/calendar-feeds", None)],
            "WD": [("GET", "/watch/radar", None), ("GET", "/watch/playlists/generated", None), ("GET", "/watch/discoveries", None), ("POST", "/watch/discoveries/rg:x/dismiss", None)],
            "WP": [("GET", "/collection-profiles/effective", None)],
        }  # fmt: skip
        for method, path, body in [route for routes in not_built.values() for route in routes]:
            r = sam.get(f"{API}{path}") if method == "GET" else sam.post(f"{API}{path}", json=body)
            assert r.status_code == 501 and r.json()["error"]["code"] == "not_supported", (path, r.text)
        # validation happens before the service: a calendar of more than about a year, a target without module type
        assert sam.get(f"{API}/watch/calendar?start=2026-01-01&end=2028-01-01").status_code == 422
        assert sam.post(f"{API}/watch/targets", json={"kind": "module"}).status_code == 422
        assert sam.post(f"{API}/watch/artists", json={"name": "No identity"}).status_code == 422
    finally:
        raw.__exit__(None, None, None)
    # the public calendar feed answers too (nothing about whether a token exists); WN deletes this line
    assert client.get(f"{API}/public/calendar/{'x' * 40}.ics").status_code == 501


# --- shared writers -----------------------------------------------------------------------------------------------


def test_change_events_dedupe_and_date_history(db: Session, client: TestClient) -> None:
    group = _group(db, "Album", "2026-05")
    key = changes.dedupe_key("announcement", group.id, "2026-05")
    first = changes.record(db, change_type="announcement", subject_kind="release_group", key=key,
                           title="<b>New</b> album‮", release_group_id=group.id, provider="musicbrainz",
                           confidence="catalog", new_value={"date": "2026-05"})  # fmt: skip
    again = changes.record(db, change_type="announcement", subject_kind="release_group", key=key,
                           release_group_id=group.id, provider="deezer")  # fmt: skip
    assert first is not None and again is None
    row = db.get(CatalogChangeEvent, first)
    assert row is not None and row.title == "New album" and row.provider == "musicbrainz"
    with pytest.raises(ValueError, match="unknown change type"):
        changes.record(db, change_type="made_up", subject_kind="release_group", key="k")
    assert changes.record_date(db, group.id, old="2026-05", new="2026-05", provider="musicbrainz") is None
    moved = changes.record_date(db, group.id, old="2026-05", new="2026-05-15", provider="musicbrainz",
                                confidence="catalog")  # fmt: skip
    assert moved is not None and (moved.old_precision, moved.new_precision) == ("month", "day")
    assert (
        db.scalar(select(ReleaseDateHistory.id).where(ReleaseDateHistory.release_group_id == group.id))
        == moved.id
    )


def test_caps_count_what_the_person_keeps(db: Session, client: TestClient) -> None:
    complete_setup(client)
    owner = _user(db)
    db.execute(text("INSERT INTO system_settings (key, value) VALUES ('watch', CAST(:v AS jsonb)) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
               {"v": '{"max_labels_per_user": 1, "max_targets_per_user": 2, "max_followed_artists_per_user": 1}'})  # fmt: skip
    usage.check_cap(db, owner, "label")
    _target(db, owner, "label", "l1")
    with pytest.raises(Conflict) as exc:
        usage.check_cap(db, owner, "label")
    assert exc.value.details == {"limit": "max_labels_per_user", "maximum": 1}
    _target(db, owner, "label", "l2", state="archived")  # archived targets don't count
    _target(db, owner, "search", "s1")
    with pytest.raises(Conflict) as exc:
        usage.check_cap(db, owner, "search")  # the search cap has room, the total doesn't
    assert exc.value.details["limit"] == "max_targets_per_user"
    db.add(FollowedArtist(user_id=owner.id, name="A", name_key="a", followed=False, monitoring="future"))
    db.flush()
    usage.check_cap(db, owner, "follow")  # monitored without following doesn't count as a follow
    db.add(FollowedArtist(user_id=owner.id, name="B", name_key="b"))
    db.flush()
    with pytest.raises(Conflict):
        usage.check_cap(db, owner, "follow")
    usage.check_cap(db, owner, "calendar_feed")
    with pytest.raises(ValueError, match="unknown cap kind"):
        usage.check_cap(db, owner, "made_up")


def test_history_rows_carry_their_release(db: Session, client: TestClient) -> None:
    complete_setup(client)
    owner = _user(db)
    group = _group(db, "Album", "2030")
    row = history.record(db, "release_announced", user_id=owner.id, release_group_id=group.id,
                         details={"title": "Album"})  # fmt: skip
    stored = db.get(CollectionHistory, row.id)
    assert stored is not None and stored.release_group_id == group.id and stored.user_id == owner.id
    assert stored.details["release_group_id"] == str(group.id)
    db.delete(group)
    db.flush()
    db.refresh(stored)
    assert stored.release_group_id is None  # the history stays (SET NULL)


def test_cleanup_applies_retention(db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    complete_setup(client)
    owner = _user(db)
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(clock, "now", lambda: now)
    old, recent = now - timedelta(days=500), now - timedelta(days=10)
    changes.record(db, change_type="addition", subject_kind="release_group", key="old", observed_at=old)
    changes.record(db, change_type="addition", subject_kind="release_group", key="new", observed_at=recent)
    db.add_all([
        WatchNotificationLedger(user_id=owner.id, subject_key="rg:1", event="release_day", sent_at=old),
        WatchNotificationLedger(user_id=owner.id, subject_key="rg:2", event="release_day", sent_at=recent),
        WatchInboxState(user_id=owner.id, item_key="rg:a", state="snoozed", snooze_until=now - timedelta(hours=1)),
        WatchInboxState(user_id=owner.id, item_key="rg:b", state="snoozed", snooze_until=now + timedelta(days=1)),
        WatchInboxState(user_id=owner.id, item_key="rg:c", state="dismissed"),
        MonitoringProviderUsage(provider="musicbrainz", day=(now - timedelta(days=200)).date(), requests=5),
        MonitoringProviderUsage(provider="musicbrainz", day=now.date(), requests=5),
    ])  # fmt: skip
    db.flush()
    result = cleanup.run(db)
    assert result == {"change_events": 1, "ledger": 1, "inbox_state": 1, "usage": 1, "snapshots": None}
    assert {s.item_key for s in db.scalars(select(WatchInboxState))} == {"rg:b", "rg:c"}


# --- merges -------------------------------------------------------------------------------------------------------


def test_merges_rekey_watch_rows(db: Session, client: TestClient) -> None:
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    owner, sam = _user(db), _user(db, "sam")
    source, target = (Composition(title=t, title_normalized=t.lower()) for t in ("Song", "Song (merged)"))
    db.add_all([source, target])
    db.flush()
    # the owner watches both: the source's target goes; Sam watches the source only: it moves
    _target(db, owner, "composition", str(source.id), provider="local", composition_id=source.id)
    kept = _target(db, owner, "composition", str(target.id), provider="local", composition_id=target.id)
    moved = _target(db, sam, "composition", str(source.id), provider="local", composition_id=source.id)
    merges.on_composition_merge(db, source.id, target.id)
    db.expire_all()
    rows = list(db.scalars(select(MonitoringTarget).where(MonitoringTarget.kind == "composition")))
    assert {r.id for r in rows} == {kept.id, moved.id}
    assert all(r.composition_id == target.id and r.ref_external_id == str(target.id) for r in rows)

    a, b = (
        Artist(name="A", sort_name="A", name_normalized="a"),
        Artist(name="B", sort_name="B", name_normalized="b"),
    )
    db.add_all([a, b])
    db.flush()
    event = changes.record(
        db, change_type="collaboration", subject_kind="artist", key="collab", artist_id=a.id
    )
    credits = _target(db, owner, "credit_role", "mbid", ref_kind="credits", artist_id=a.id)
    merges.on_artist_merge(db, a.id, b.id)
    db.expire_all()
    stored = db.get(CatalogChangeEvent, event)
    assert stored is not None and stored.artist_id == b.id
    assert db.get(MonitoringTarget, credits.id).artist_id == b.id  # type: ignore[union-attr]


# --- scheduled passes ---------------------------------------------------------------------------------------------


def test_scheduled_passes_cost_nothing_until_used(db: Session, client: TestClient, monkeypatch: Any) -> None:
    from sonara.services.watch import detect
    from sonara.worker import tasks_watch as tasks

    complete_setup(client)
    for task in (tasks.detect, tasks.targets, tasks.reminders, tasks.digest, tasks.radar):
        assert task.run() == {"skipped": "nothing_to_do"}, task.name
    assert tasks.cleanup.run() == {
        "change_events": 0,
        "ledger": 0,
        "inbox_state": 0,
        "usage": 0,
        "snapshots": None,  # WD: a count once Radar's archive (radar.cleanup_snapshots) is built
    }
    owner = _user(db)
    db.add(FollowedArtist(user_id=owner.id, name="A", name_key="a", musicbrainz_artist_id=uuid.uuid4(),
                          monitoring="future"))  # fmt: skip
    _target(db, owner, "label", "l1")
    db.commit()
    # something is watched, but monitoring is off on the server: no provider request
    assert tasks.detect.run() == {"skipped": "nothing_to_do"}
    assert tasks.targets.run() == {"skipped": "nothing_to_do"}
    assert tasks.digest.run() == {"skipped": "not_built"}  # WN changes this line once its digest is built
    db.execute(text("INSERT INTO system_settings (key, value) VALUES ('collections', CAST(:v AS jsonb)) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
               {"v": '{"monitoring_enabled": true}'})  # fmt: skip
    db.commit()
    # batched detection (WE): one fresh-releases request, answered here without a network
    monkeypatch.setattr(detect, "fetch_fresh_releases", lambda budget, *, days: [])
    assert tasks.detect.run() == {"fetched": 0, "matched": 0, "marked": 0}
    result = tasks.targets.run()  # WE's pass around WS's targets and WM's videos (not_built until both exist)
    assert result == {"skipped": "not_built"} or "checked" in result
    with get_engine().connect() as conn:
        errors = conn.execute(
            text("SELECT count(*) FROM scheduled_tasks WHERE last_error IS NOT NULL")
        ).scalar()
    assert errors == 0


# --- migration 0069 on existing data ------------------------------------------------------------------------------


def _migrate(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_0068(migrated_db: str, db_clean: None) -> Iterator[None]:
    _migrate("0068")
    try:
        yield
    finally:
        upgrade_to_head()


def _today() -> date:
    return datetime.now(UTC).date()


def test_migration_backfills_existing_data(at_0068: None) -> None:
    engine = get_engine()
    today = _today()
    this_year, next_year = str(today.year), str(today.year + 1)
    user, other = uuid.uuid4(), uuid.uuid4()
    groups = {name: uuid.uuid4() for name in ("past_day", "future_day", "past_year", "this_year", "this_year_out",
                                               "future_month", "undated", "cancelled", "withdrawn")}  # fmt: skip
    dates = {"past_day": "2020-05-01", "future_day": f"{next_year}-02-03", "past_year": "2019",
             "this_year": this_year, "this_year_out": this_year, "future_month": f"{next_year}-07",
             "undated": None, "cancelled": "2021-01-01", "withdrawn": "2021-01-01"}  # fmt: skip
    with engine.begin() as conn:
        for uid, name in ((user, "fan"), (other, "other")):
            conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) "
                              "VALUES (:id, :n, :n, 'x')"), {"id": uid, "n": name})  # fmt: skip
        for name, gid in groups.items():
            conn.execute(text("INSERT INTO release_groups (id, title, title_key, first_release_date, refreshed_at) "
                              "VALUES (:id, :t, :t, :d, now())"), {"id": gid, "t": name, "d": dates[name]})  # fmt: skip
        editions = [(groups["this_year_out"], "single", None, "2000-01-01"),
                    (groups["cancelled"], "x", "cancelled", None), (groups["cancelled"], "y", "cancelled", None),
                    (groups["withdrawn"], "z", "withdrawn", None), (groups["withdrawn"], "v", "cancelled", None)]  # fmt: skip
        for gid, title, status, released in editions:
            conn.execute(text("INSERT INTO release_editions (id, release_group_id, title, status, release_date) "
                              "VALUES (:id, :g, :t, :s, :d)"),
                         {"id": uuid.uuid4(), "g": gid, "t": title, "s": status, "d": released})  # fmt: skip
        for name, key, mode, paused, created in (("A", "a", "future", True, "2025-01-02T03:04:05Z"),
                                                 ("B", "b", "disabled", False, "2025-06-01T00:00:00Z")):  # fmt: skip
            conn.execute(text("INSERT INTO followed_artists (id, user_id, name, name_key, monitoring, "
                              "monitoring_paused_at, created_at) VALUES (:id, :u, :n, :k, :m, "
                              "CASE WHEN :p THEN now() END, CAST(:c AS timestamptz))"),
                         {"id": uuid.uuid4(), "u": user, "n": name, "k": key, "m": mode, "p": paused, "c": created})  # fmt: skip
        conn.execute(text("INSERT INTO user_preferences (user_id, preferences, muted_notifications) VALUES "
                          "(:u, CAST(:p AS jsonb), ARRAY['collections']), (:o, '{}'::jsonb, ARRAY[]::varchar[])"),
                     {"u": user, "o": other, "p": '{"notification_frequency": {"collections": "weekly"}}'})  # fmt: skip
        for name, categories in (("W", ["collections"]), ("X", ["library"])):
            conn.execute(text("INSERT INTO webhooks (id, user_id, name, kind, url_encrypted, url_hint, categories) "
                              "VALUES (:id, :u, :n, 'generic', :url, 'h', :c)"),
                         {"id": uuid.uuid4(), "u": user, "n": name, "url": b"\x00", "c": categories})  # fmt: skip
        conn.execute(text("INSERT INTO system_settings (key, value) VALUES ('collections', CAST(:v AS jsonb)) "
                          "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
                     {"v": '{"digest_frequency": "weekly", "history_days": 365}'})  # fmt: skip
    upgrade_to_head()
    with Session(engine) as db:
        lifecycles = {name: db.get(ReleaseGroup, gid).lifecycle for name, gid in groups.items()}  # type: ignore[union-attr]
        assert lifecycles == {"past_day": "released", "future_day": "scheduled", "past_year": "released",
                              "this_year": "announced", "this_year_out": "released", "future_month": "announced",
                              "undated": "unconfirmed", "cancelled": "cancelled", "withdrawn": "withdrawn"}  # fmt: skip
        precision = {name: db.get(ReleaseGroup, gid).date_precision for name, gid in groups.items()}  # type: ignore[union-attr]
        assert precision["past_day"] == "day" and precision["this_year"] == "year"
        assert precision["future_month"] == "month" and precision["undated"] == "unknown"
        undated = db.get(ReleaseGroup, groups["undated"])
        dated = db.get(ReleaseGroup, groups["future_day"])
        assert undated is not None and undated.date_confidence is None and undated.announced_at is None
        assert dated is not None and dated.date_confidence == "catalog" and dated.announced_at is not None
        assert dated.checked_at is not None
        follows = {f.name: f for f in db.scalars(select(FollowedArtist))}
        assert all(f.followed for f in follows.values())
        assert follows["A"].followed_at == datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
        assert (
            follows["A"].monitoring_paused_reason == "cap" and follows["B"].monitoring_paused_reason is None
        )
        prefs = dict(db.execute(text("SELECT user_id, preferences FROM user_preferences")).all())
        assert prefs[user]["notification_frequency"] == {"collections": "weekly", "watch": "weekly"}
        assert prefs[other] == {}
        muted = dict(db.execute(text("SELECT user_id, muted_notifications FROM user_preferences")).all())
        assert muted[user] == ["collections", "watch"] and muted[other] == []
        hooks = dict(db.execute(text("SELECT name, categories FROM webhooks")).all())
        assert hooks == {"W": ["collections", "watch"], "X": ["library"]}
        settings = dict(db.execute(text("SELECT key, value FROM system_settings")).all())
        assert settings["watch"] == {"digest_frequency": "weekly"}
        assert settings["collections"]["history_days"] == 400

        # what only Phase 37 can hold, which the downgrade must take back
        db.add_all(
            [
                FollowedArtist(user_id=user, name="A", name_key="a", musicbrainz_artist_id=uuid.uuid4()),
                FollowedArtist(user_id=user, name="A", name_key="a", musicbrainz_artist_id=uuid.uuid4()),
            ]
        )
        db.add(WatchCalendarFeed(user_id=user, name="Feed", token_hash=b"\x01" * 32, token_encrypted=b"x",
                                 prefix="abc"))  # fmt: skip
        db.execute(text("INSERT INTO notifications (id, user_id, category, title) VALUES (:id, :u, 'watch', "
                        "'Out now')"), {"id": uuid.uuid4(), "u": user})  # fmt: skip
        db.commit()
    _migrate("0068")
    with engine.connect() as conn:
        names = sorted(
            r[0] for r in conn.execute(text("SELECT name_key FROM followed_artists WHERE name = 'A'"))
        )
        assert len(names) == 3 and names[0] == "a" and all(n.startswith("a #") for n in names[1:])
        assert conn.execute(text("SELECT count(*) FROM notifications WHERE category = 'watch'")).scalar() == 0
        assert conn.execute(text("SELECT value FROM system_settings WHERE key = 'watch'")).first() is None
        assert conn.execute(text("SELECT value->>'history_days' FROM system_settings WHERE key = 'collections'")
                            ).scalar() == "365"  # fmt: skip
        assert conn.execute(text("SELECT categories FROM webhooks WHERE name = 'W'")).scalar() == [
            "collections"
        ]
        assert conn.execute(text("SELECT to_regclass('monitoring_targets')")).scalar() is None
