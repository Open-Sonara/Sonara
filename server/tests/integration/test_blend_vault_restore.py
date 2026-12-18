"""Sonara Blend (Phase 42) and recovery points: what the Recovery Explorer lists, who may restore a Blend, one that is gone
coming back as it was but with what people decided since, one that is still there getting its settings and playlists (and
never people, votes or consent) under every policy, undoing it, and a Blend's collections and kept playlists restored on
their own. Restores skip without CREATEDB."""

from __future__ import annotations

import json
import random
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.db import session as db_session
from sonara.models import (
    Blend,
    BlendAppearance,
    BlendChallenge,
    BlendCompatibility,
    BlendCurated,
    BlendEntry,
    BlendFeedback,
    BlendGuest,
    BlendInvitation,
    BlendMember,
    BlendNote,
    BlendRecap,
    BlendSnapshot,
    BlendTasteProfile,
    Playlist,
    Track,
    User,
    VaultStagingDatabase,
)
from sonara.services.blend import access, config, consent, library, members, service
from sonara.services.vault import config as vault_config
from sonara.services.vault import (
    deletions,
    engine_catalog,
    paths,
    recovery_instance,
    restore_index,
    restore_staging,
)
from tests import blend_helpers as h
from tests import blend_library_helpers as lh
from tests.helpers import ApiClient, login
from tests.integration import recycle_helpers
from tests.integration.test_vault_recovery_cli import _cli, _installation
from tests.integration.test_vault_restore_explorer import catalog_point
from tests.vault_helpers import builtin_destination, make_point, run_jobs_inline, temp_database

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
journal = recycle_helpers.journal

API = "/api/v1"


@pytest.fixture
def trip(db: Session) -> tuple[Blend, dict[str, User]]:
    return lh.road_trip(db)


@pytest.fixture
def blend(trip: tuple[Blend, dict[str, User]]) -> Blend:
    return trip[0]


@pytest.fixture
def people(trip: tuple[Blend, dict[str, User]]) -> dict[str, User]:
    return trip[1]


@pytest.fixture
def staging(db_clean: None, vault_dir: Path) -> Any:
    """Restores from a recovery point need a staging database."""
    from sonara.db.session import session_scope

    if not restore_staging.can_create():
        pytest.skip("the test database role can't create databases")
    yield
    with session_scope() as db:
        for stage in db.scalars(select(VaultStagingDatabase).where(VaultStagingDatabase.state != "dropped")):
            restore_staging._drop_database(stage.database_name)
            stage.state = "dropped"


def _api(app: Any, name: str) -> ApiClient:
    return login(TestClient(app), name, h.PASSWORD)


def _count(db: Session, model: Any, *where: Any) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _restore(api: ApiClient, dispatched: list[Any], point_id: uuid.UUID, kind: str, entity_id: uuid.UUID, policy: str,
             **decisions: str) -> dict[str, Any]:  # fmt: skip
    """Preview and run a restore of one thing; ``item`` is its preview, ``outcome`` what happened."""
    selection = {"items": [{"type": kind, "id": str(entity_id)}]}
    r = api.post(f"{API}/vault/restores/preview",
                 json={"point_id": str(point_id), "selection": selection, "conflict_policy": policy})  # fmt: skip
    assert r.status_code == 202, r.text
    restore_id = r.json()["id"]
    run_jobs_inline(dispatched)
    preview = api.get(f"{API}/vault/restores/{restore_id}").json()["preview"]
    assert preview["state"] == "ready", preview
    key = f"{kind}:{entity_id}"
    body = {"restore_id": restore_id, "decisions": {key: decisions["decision"]} if decisions else {}}
    r = api.post(f"{API}/vault/restores", json=body)
    out: dict[str, Any] = {"id": restore_id, "item": preview["items"][0]}
    if r.status_code != 202:
        return out | {"refused": r.json()["error"]}
    run_jobs_inline(dispatched)
    done = api.get(f"{API}/vault/restores/{restore_id}").json()
    return out | {"outcome": done["results"]["entities"][key]}


def test_the_catalog_names_blends_and_nobody_in_them(
    db: Session, blend: Blend, people: dict[str, User], tmp_path: Path
) -> None:
    target = tmp_path / "catalog.jsonl"
    assert engine_catalog.write_catalog(db, target)["counts"]["blend"] == 1
    lines = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
    [line] = [r for r in lines if r["k"] == "blend"]
    assert line == {"k": "blend", "id": str(blend.id), "owner_id": str(people["ana"].id), "name": "Road trip",
                    "kind": "group", "status": "active"}  # fmt: skip
    row = restore_index.record_row(line)
    assert row is not None and (row[0], row[3], row[6]) == ("blends", "Road trip", str(people["ana"].id))
    assert restore_index.ENTITY_TYPES["blends"] == "blend" and "blends" in restore_index.PERSONAL_KINDS


@pytest.mark.usefixtures("vault_dir")
def test_the_explorer_shows_a_blend_to_its_owner_and_never_whose_it_is(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any], tmp_path: Path
) -> None:
    listing = tmp_path / "catalog.jsonl"
    engine_catalog.write_catalog(db, listing)
    records = [json.loads(line) for line in listing.read_text(encoding="utf-8").splitlines()]
    point = catalog_point(db, builtin_destination(db), records)
    url = f"{API}/vault/recovery-points/{point.id}/contents"
    ana, ben, root = (_api(app, n) for n in ("ana", "ben", "root"))
    assert ana.get(url).json()["state"] == "preparing"
    run_jobs_inline(dispatched)
    mine = ana.get(url, params={"kind": "blends"}).json()
    assert [(i["id"], i["owner_id"]) for i in mine["items"]] == [(str(blend.id), str(people["ana"].id))]
    assert ben.get(url, params={"kind": "blends"}).json()["items"] == []
    assert ben.get(f"{url}/blends/{blend.id}").status_code == 404
    # an administrator sees that it's there; its owner may take part in it without their name
    seen = root.get(url, params={"kind": "blends"}).json()["items"]
    assert [(i["name"], i["owner_id"]) for i in seen] == [("Road trip", None)]
    assert str(people["ana"].id) not in root.get(f"{url}/blends/{blend.id}").text
    asked = root.get(url, params={"kind": "blends", "owner_id": str(people["ana"].id)}).json()
    assert asked["items"] == []


@pytest.mark.usefixtures("staging")
def test_a_blend_that_is_gone_comes_back(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    blend_id = blend.id
    robin = lh.guest(db, blend, "Robin").id
    made_id = library.create(db, blend, "curated", actor=ana).collection.id
    point = make_point(db, builtin_destination(db))
    lh.leaves(db, blend, ben)
    consent.change(
        db, blend, h.member(db, blend, cleo), consent.Choices(sharing=config.Sharing(tracks=False))
    )
    db.commit()
    service.delete(db, blend)  # without the bin
    db.commit()
    # someone who isn't its owner learns nothing
    refused = _restore(_api(app, "cleo"), dispatched, point.id, "blend", blend_id, "missing_only")
    assert refused["item"]["status"] == "forbidden" and "Road trip" not in json.dumps(refused)
    assert str(ana.id) not in json.dumps(refused)  # nor whose it was
    assert db.get(Blend, blend_id) is None

    done = _restore(
        _api(app, "ana"), dispatched, point.id, "blend", blend_id, "copy"
    )  # it's gone: simply restored
    assert done["item"]["status"] == "missing" and done["item"]["rows"]["blend_snapshots"] == 2
    assert not {"blend_feedback", "blend_invitations", "blend_guests"} & set(done["item"]["rows"])
    assert done["outcome"]["outcome"] == "restored" and "blend_feedback" not in json.dumps(done["outcome"])
    db.expire_all()
    back = db.get(Blend, blend_id)
    assert back is not None and back.name == "Road trip"
    assert lh.active(db, blend_id) == {ana.id, cleo.id, dan.id}  # not Ben
    # nor the guest, their entries, ratings, votes and notes, though they were there when the point was made
    assert db.get(BlendMember, robin).status == "left"  # type: ignore[union-attr]
    assert _count(db, BlendGuest) == 0 and _count(db, BlendNote) == 0
    assert _count(db, BlendFeedback, BlendFeedback.member_id == robin) == 0
    assert h.member(db, back, cleo).sharing == {} and consent.outdated(back, h.member(db, back, cleo))
    assert h.member(db, back, dan).sharing == config.Sharing().model_dump()
    assert set(lh.shares(db, made_id)) == {dan.id}  # not Cleo: anonymous until they confirm
    assert _count(db, BlendInvitation) == 0


@pytest.mark.usefixtures("staging")
def test_a_blend_that_is_there_gets_its_settings_and_playlists_back(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    blend_id = blend.id
    first, second = db.scalars(select(BlendSnapshot.id).order_by(BlendSnapshot.number)).all()
    point = make_point(db, builtin_destination(db))
    # after the point: renamed, the first playlist cleaned up, a new one made, Ben gone, Cleo against a track
    lh.leaves(db, blend, ben)
    blend, granted = access.get_blend(db, ana, blend_id, "configure", lock=True)
    service.update_settings(db, blend, {"name": "Winter", "mode": "discovery"}, actor=ana, granted=granted)
    third = h.snapshot(db, blend, [h.entry(h.song(db, "New"))]).id
    db.execute(delete(BlendSnapshot).where(BlendSnapshot.id == first))
    db.add(BlendFeedback(blend_id=blend_id, member_id=h.member(db, blend, cleo).id, recording_key="s:abc",
                         aspect="veto", value="veto"))  # fmt: skip
    db.execute(delete(BlendCurated))
    db.commit()
    api = _api(app, "ana")

    def state() -> tuple[str, str, list[uuid.UUID], int]:
        db.expire_all()
        row = db.get(Blend, blend_id)
        assert row is not None
        playlists = list(db.scalars(select(BlendSnapshot.id).order_by(BlendSnapshot.number)))
        assert lh.active(db, blend_id) == {ana.id, cleo.id, dan.id}  # whatever is restored
        assert (
            h.member(db, row, cleo).sharing == config.Sharing().model_dump()
        )  # nobody is asked again either
        return row.name, row.mode, playlists, _count(db, BlendFeedback)

    assert state() == ("Winter", "discovery", [second, third], 4)
    # a copy is never made, and a Blend that is there stays as it is with "only what's missing"
    copied = _restore(api, dispatched, point.id, "blend", blend_id, "copy")
    assert copied["item"]["action"] == "skip" and "copied" in copied["item"]["reason"]
    asked = _restore(api, dispatched, point.id, "blend", blend_id, "ask", decision="copy")
    assert asked["refused"]["details"]["reason"] == "not_copyable"
    assert (
        _restore(api, dispatched, point.id, "blend", blend_id, "missing_only")["outcome"]["outcome"]
        == "kept_current"
    )
    assert state() == ("Winter", "discovery", [second, third], 4)

    merged = _restore(api, dispatched, point.id, "blend", blend_id, "merge")
    assert merged["outcome"]["outcome"] == "added_missing"
    assert state() == ("Winter", "discovery", [first, second, third], 4)
    assert db.get(Blend, blend_id).current_snapshot_id == third  # type: ignore[union-attr]
    old = db.get(BlendSnapshot, first)
    assert old is not None and old.current_to is not None
    assert _count(db, BlendCurated) == 0  # Ben pinned it, and Ben left

    replaced = _restore(api, dispatched, point.id, "blend", blend_id, "use_backup")
    assert replaced["outcome"]["outcome"] == "replaced"
    assert state() == ("Road trip", "balanced", [first, second, third], 4)

    # undoing the merge takes out the playlist it had added; undoing the other one puts the settings back
    # an administrator doesn't see who restored it: that says who runs it
    root = _api(app, "root")
    assert root.get(f"{API}/vault/restores/{merged['id']}").status_code == 404
    assert root.get(f"{API}/vault/restores").json()["items"] == []
    assert len(api.get(f"{API}/vault/restores").json()["items"]) >= 2
    for restore in (merged, replaced):
        assert api.post(f"{API}/vault/restores/{restore['id']}/undo").status_code == 202
        run_jobs_inline(dispatched)
    assert state() == ("Winter", "discovery", [second, third], 4)


@pytest.mark.usefixtures("staging")
def test_settings_that_ask_for_more_need_everyones_yes_again(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, dan = people["ana"], people["dan"]
    blend_id = blend.id
    point = make_point(db, builtin_destination(db))
    blend, granted = access.get_blend(db, ana, blend_id, "configure", lock=True)
    service.update_settings(db, blend, {"sharing_request": {"history": False}}, actor=ana, granted=granted)
    db.commit()
    assert not consent.outdated(blend, h.member(db, blend, dan))
    _restore(_api(app, "ana"), dispatched, point.id, "blend", blend_id, "use_backup")
    db.expire_all()
    back = db.get(Blend, blend_id)
    assert back is not None and consent.outdated(back, h.member(db, back, dan))


@pytest.mark.usefixtures("staging")
def test_a_blend_that_changed_hands_is_the_new_owners_to_restore(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, blend_id = people["ana"], people["ben"], blend.id
    point = make_point(db, builtin_destination(db))
    for person, role in ((ana, "administrator"), (ben, "owner")):
        place = h.member(db, blend, person).id
        db.execute(update(BlendMember).where(BlendMember.id == place).values(role=role))
    db.execute(update(Blend).values(name="Ben's now"))
    db.commit()
    before = _restore(_api(app, "ana"), dispatched, point.id, "blend", blend_id, "use_backup")
    assert before["item"]["status"] == "forbidden" and before["outcome"]["outcome"] == "not_restored"
    after = _restore(_api(app, "ben"), dispatched, point.id, "blend", blend_id, "use_backup")
    assert after["outcome"]["outcome"] == "replaced"
    db.expire_all()
    back = db.get(Blend, blend_id)
    assert back is not None and back.name == "Road trip"
    owner = library.owner_of(db, back)
    assert owner is not None and owner[1].id == ben.id


@pytest.mark.usefixtures("staging")
def test_a_blends_collection_on_its_own(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    made_id = library.create(db, blend, "curated", actor=ana).collection.id
    point = make_point(db, builtin_destination(db))
    lh.leaves(db, blend, ben)
    api = _api(app, "ana")
    for policy in ("merge", "use_backup"):  # the old shares would let Ben in again
        done = _restore(api, dispatched, point.id, "collection", made_id, policy)
        assert done["outcome"]["outcome"] in ("merged", "added_missing", "replaced")
        db.expire_all()
        assert set(lh.shares(db, made_id)) == {cleo.id, dan.id}, policy
        assert [f.collection.id for f in library.links(db, blend.id)] == [made_id]
    copied = _restore(api, dispatched, point.id, "collection", made_id, "copy")
    db.expire_all()
    assert lh.shares(db, uuid.UUID(copied["outcome"]["live_id"])) == {}
    assert [f.collection.id for f in library.links(db, blend.id)] == [made_id]
    # unlinked since: it stays unlinked
    library.unlink(db, blend, made_id, actor=ana)
    db.commit()
    for policy in ("merge", "use_backup"):
        _restore(api, dispatched, point.id, "collection", made_id, policy)
        db.expire_all()
        assert library.links(db, blend.id) == [] and lh.shares(db, made_id) == {}, policy


@pytest.mark.usefixtures("staging")
def test_a_kept_playlist_no_blend_keeps_anymore_comes_back_as_an_ordinary_one(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ben, cleo = people["ben"], people["cleo"]
    bens, cleos = (h.keep(db, blend, who, [h.song(db, f"Kept by {who.username}")]).id for who in (ben, cleo))
    point = make_point(db, builtin_destination(db))
    lh.leaves(db, blend, ben)
    db.execute(delete(Playlist).where(Playlist.id == bens))
    db.commit()
    _restore(_api(app, "ben"), dispatched, point.id, "playlist", bens, "missing_only")
    _restore(_api(app, "cleo"), dispatched, point.id, "playlist", cleos, "use_backup")
    db.expire_all()
    assert db.get(Playlist, bens).kind == "custom"  # type: ignore[union-attr]
    assert db.get(Playlist, cleos).kind == "blend"  # type: ignore[union-attr]
    assert h.member(db, blend, cleo).playlist_id == cleos


def test_the_server_rebuilt_on_the_command_line(
    db: Session,
    blend: Blend,
    people: dict[str, User],
    vault_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``sonara vault restore`` into an empty database: what people decided after the backup was made holds there, no guest
    comes back and no link works. The backup holds all a Blend makes: votes waiting for the tick, when tracks were in the
    playlist, a Rewind, a quiz, compatibility and kept playlists (taste profiles aren't backed up). In none of it is
    anybody who left, nobody shares more than now, what waited for the tick is still only its author's, and nothing names
    Cleo, who is anonymous until she confirms her choices again."""
    from sonara.services.blend import appearances, challenges, feedback, recaps, recordings, voting
    from sonara.services.blend.challenges import Wanted
    from tests import blend_experience_helpers as x

    ana, ben, cleo, dan = (people[n].id for n in ("ana", "ben", "cleo", "dan"))
    a, b, c, d = (h.member(db, blend, people[n]) for n in ("ana", "ben", "cleo", "dan"))
    blend_id, ids = blend.id, {"ana": a.id, "ben": b.id, "cleo": c.id, "dan": d.id}
    gone, there = (lh.guest(db, blend, name).id for name in ("Robin", "Uli"))
    shown = db.scalars(
        select(BlendEntry)
        .where(BlendEntry.snapshot_id == blend.current_snapshot_id)
        .order_by(BlendEntry.position)
    ).all()
    liked, other = (recordings.Recording(e.recording_key, e.track_id, None, e.title) for e in shown[:2])
    for member in (b, d):  # without a name: from the next tick on
        assert not feedback.give(db, blend, member, other, "reaction", "love", anonymous=True)
    # a change that waits
    assert not feedback.give(db, blend, d, liked, "reaction", "dislike", anonymous=True)
    assert appearances.absorb(db, blend) == 1
    recaps.build(db, blend, "lifetime", "all")
    for n, member in enumerate((b, c, d)):
        x.added(db, member, h.song(db, f"Added {n}"))
    quiz = challenges.create(
        db, blend, people["ana"], a.id, Wanted("who_added", count=10), rng=random.Random(7)
    )
    db.commit()
    # each question asks about Ben, Cleo or a guest
    asks_about = {str(i) for i in (ids["ben"], ids["cleo"], gone, there)}
    assert quiz.questions and all(asks_about & set(q["members"]) for q in quiz.questions)
    x.scored(db, blend, a, b, 0.8, utcnow())
    x.scored(db, blend, c, d, 0.6, utcnow())
    for name in ("ana", "ben", "cleo", "dan"):
        h.store_profile(db, people[name])
    track = db.get_one(Track, shown[0].track_id)
    kept = {n: h.keep(db, blend, people[n], [track]).id for n in ("ben", "dan")}
    destination = builtin_destination(db)
    point = make_point(db, destination)
    lh.leaves(db, blend, people["ben"])
    members.erase(db, blend, db.get_one(BlendMember, gone))
    consent.change(
        db, blend, h.member(db, blend, people["cleo"]), consent.Choices(sharing=config.Sharing(tracks=False))
    )
    db.commit()
    assert deletions.mirror(db)["written"] == 2  # the records are kept with the backups
    db.commit()
    deletions.journal_path().unlink(missing_ok=True)  # the old server is lost
    repo = paths.repo_dir()

    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "data")
    monkeypatch.setattr(recovery_instance, "running_services", lambda: [])
    with temp_database() as url, _installation(monkeypatch, url):
        code, out, err = _cli(capsys, "restore", "--repo", str(repo), "--point", str(point.id), "--yes",
                              "--work-dir", str(tmp_path / "work"))  # fmt: skip
        assert code == 0, out + err
        with db_session.session_scope() as new:
            back = new.get(Blend, blend_id)
            assert back is not None and back.name == "Road trip"
            rows = {m.id: m for m in new.scalars(select(BlendMember))}
            assert {m.user_id for m in rows.values() if m.status == "active"} == {ana, cleo, dan}
            assert ben not in {m.user_id for m in rows.values() if m.sharing}
            assert rows[gone].status == rows[there].status == "left"
            asked = next(m for m in rows.values() if m.user_id == cleo)
            assert asked.sharing == {} and asked.anonymous and consent.outdated(back, asked)
            assert _count(new, BlendGuest) == 0 and _count(new, BlendNote) == 0
            assert _count(new, BlendInvitation, BlendInvitation.revoked_at.is_(None)) == 0
            assert _count(new, BlendSnapshot) == 2
            done = vault_config.recovery(new).checklist["deletions"]
            assert done["status"] == "done" and done["imported"] == 2 and done["blends"]["guests"] == 2
            # votes: Ana's, Cleo's and Dan's, and Dan's that waits (Ben's went with him); what waits is only Dan's
            yes, later = liked.recording_key, other.recording_key
            votes = {(v.member_id, v.recording_key): v for v in new.scalars(select(BlendFeedback))}
            assert set(votes) == {(ids[n], yes) for n in ("ana", "cleo", "dan")} | {(ids["dan"], later)}
            waiting = votes[ids["dan"], later]
            assert (waiting.value, waiting.held, waiting.anonymous) == ("love", True, True)
            assert votes[ids["dan"], yes].next_value == "dislike"
            assert voting.standings(new, back, [later])[later].votes == {}
            counted = voting.standings(new, back, [yes])[yes].votes
            assert counted[ids["dan"]] == {"reaction": "like"} and ids["ben"] not in counted
            own = feedback.own(new, back, ids["dan"], [yes, later])
            assert (own[later]["reaction"], own[yes]["reaction"]) == ("love", "dislike")
            # what was made of it: nothing about Ben, the playlist's past stays, profiles are made again
            assert _count(new, BlendAppearance) > 0 and _count(new, BlendTasteProfile) == 0
            pairs = new.scalars(
                select(BlendCompatibility).where(BlendCompatibility.member_a.is_not(None))
            ).all()
            assert ids["ben"] not in {p.member_a for p in pairs} | {p.member_b for p in pairs}
            for stored in (
                *new.scalars(select(BlendRecap.data)),
                *new.scalars(select(BlendChallenge.questions)),
            ):
                assert str(ids["ben"]) not in json.dumps(stored)
            # kept playlists: Ben's is an ordinary one now, Dan's still follows the Blend
            assert new.get_one(Playlist, kept["ben"]).kind == "custom"
            assert (
                new.get_one(Playlist, kept["dan"]).kind == "blend"
                and rows[ids["dan"]].playlist_id == kept["dan"]
            )
            assert new.get(BlendChallenge, quiz.id) is None  # nobody it asked about may be in it now
            # nothing names Cleo, nor Ben
            report, _ = recaps.get(new, back, new.get_one(User, ana), "lifetime", "all")
            assert "Cleo" not in json.dumps(report, default=str) and "Ben" not in json.dumps(
                report, default=str
            )
