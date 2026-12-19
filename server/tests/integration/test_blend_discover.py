"""Music new to everyone in a Blend (decisions §7.6, spec 57.12): where it is looked for, that nobody here has played it as
far as they share it, what is never offered, and what people can do with it. No provider is asked anything: the sources
are stand-ins; votes, exclusions and how artists are alike are the real ones."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendJob,
    DiscoveryCandidate,
    DiscoveryFeedback,
    RecommendationHide,
    RecommendationOffer,
    WishlistItem,
)
from sonara.providers.catalog.base import ExternalTrack
from sonara.services.blend import discover, jobs, registry
from sonara.services.external_discovery import sources
from tests import blend_helpers as h
from tests.blend_generation_helpers import Scene, exclude, external, fan, scene, vote
from tests.helpers import login

pytestmark = pytest.mark.integration

Dispatched = list[tuple[str, dict[str, Any]]]
BLENDS = "/api/v1/blends"


@pytest.fixture
def duo(db: Session) -> dict[str, Any]:
    """Ana and Ben know two tracks of each rock artist; jazz is new to both."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, jazz = scene(db, "rock", artists=6, each=6), scene(db, "jazz", artists=3, each=6)
    for user in (ana, ben):
        h.store_profile(db, user, fan(rock, knows=2))
    blend = h.make_blend(db, ana, ben)
    return {"ana": ana, "ben": ben, "rock": rock, "jazz": jazz, "blend": blend}


def look(db: Session, blend: Blend, dispatched: Dispatched) -> BlendJob:
    job = discover.look(db, blend)
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert job.status == "completed", job.error
    return job


def found(db: Session, blend: Blend) -> list[BlendDiscovery]:
    return list(
        db.scalars(
            select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id).order_by(BlendDiscovery.score)
        )
    )


def ids(things: Any) -> set[str]:
    return {f"t:{t.id}" for t in things}


def known(where: Scene) -> set[str]:
    return ids(t for a in where.artists for t in where.tracks[a.id][:2])


# --- the library ------------------------------------------------------------------------------------------------------


def test_the_library_has_music_nobody_here_knows(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    rock, jazz, blend = duo["rock"], duo["jazz"], duo["blend"]
    # (they made a track together: to the library they are alike, ``bridging.similar_artists``)
    h.song(db, "Together", artist=rock.artists[0], featured=[jazz.artists[0]], genres=[rock.genre])
    db.commit()
    with h.recorded_signals() as seen:
        job = look(db, blend, dispatched)
    rows = found(db, blend)
    assert job.result["found"] == len(rows) and len(rows) >= 12
    assert len(seen.of("discovery_created")) == 1
    assert set(seen.of("discovery_created")[0].discovery_ids) == {r.id for r in rows}
    assert not {r.recording_key for r in rows} & known(rock)
    by = Counter(a.id for r in rows for a in (*rock.artists, *jazz.artists) if r.recording_key in
                 ids(rock.tracks.get(a.id) or jazz.tracks.get(a.id) or []))  # fmt: skip
    assert max(by.values()) <= discover.PER_ARTIST
    like = next(r for r in rows if r.recording_key in ids(jazz.tracks[jazz.artists[0].id]))
    assert (like.reason, like.source, like.status) == ("similar_artist", "library", "new")
    assert like.sources["seed"]["label"] == rock.artists[0].name
    assert len(like.sources["members"]) == 2 and 0 < like.score <= 1
    assert not any(isinstance(v, float) for v in like.sources.values())
    # Phase 43: each person's own Insights remember what the Blend offered them
    offered = db.scalars(select(RecommendationOffer)).all()
    assert {(o.surface, o.algorithm, tuple(o.sets)) for o in offered} == {
        ("blend", "blend_discovery", (f"blend:{blend.id}",))
    }
    for person in (duo["ana"], duo["ben"]):
        assert {o.recording_key for o in offered if o.user_id == person.id} == {r.recording_key for r in rows}
    look(db, blend, dispatched)  # again: nothing twice
    keys = [r.recording_key for r in found(db, blend)]
    assert len(keys) == len(set(keys))


def test_new_means_nobody_has_played_it(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    """A profile holds a person's strongest tracks; the rest of their plays count too, as far as they share them."""
    blend, rock, ben = duo["blend"], duo["rock"], duo["ben"]
    unheard = [t for a in rock.artists for t in rock.tracks[a.id][2:]]
    for track in unheard:
        h.plays(db, ben, track, 1, days_ago=30)
    look(db, blend, dispatched)
    assert not {r.recording_key for r in found(db, blend)} & ids(unheard)


@pytest.mark.parametrize("case", ["history off", "before they joined in", "in a private session", "long ago"])
def test_plays_somebody_doesnt_share_are_not_looked_at(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, case: str
) -> None:
    blend, rock, ben = duo["blend"], duo["rock"], duo["ben"]
    unheard = [t for a in rock.artists for t in rock.tracks[a.id][2:]]
    days = 500 if case == "long ago" else 30
    for track in unheard:
        h.plays(db, ben, track, 1, days_ago=days)
    if case == "history off":
        h.share(db, blend, ben, history=False)
    elif case == "long ago":
        h.share(db, blend, ben, historical=False)
    elif case == "before they joined in":
        since = utcnow().date() - timedelta(days=7)
        h.member(db, blend, ben).history_from = since
        db.commit()
        h.store_profile(db, ben, fan(rock, knows=2), since=since)
    else:
        h.private_session(db, ben, utcnow() - timedelta(days=31), utcnow() - timedelta(days=29))
    look(db, blend, dispatched)
    assert {r.recording_key for r in found(db, blend)} & ids(unheard)


def test_what_is_never_offered(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend, rock, ana, ben = duo["blend"], duo["rock"], duo["ana"], duo["ben"]
    hidden, dismissed, blocked, vetoed = rock.artists[:4]
    db.add(RecommendationHide(user_id=ana.id, entity_type="artist", entity_id=hidden.id))
    for track in rock.tracks[dismissed.id]:
        db.add(RecommendationHide(user_id=ben.id, entity_type="track", entity_id=track.id))
    blend.voting = {**blend.voting, "rule": "any", "applies_to": "everything"}
    db.commit()
    exclude(db, blend, "artist", str(blocked.id), by=ana)
    for track in rock.tracks[vetoed.id]:
        vote(db, blend, ben, track, "veto")
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    h.join(db, blend, cleo)
    explicit = rock.tracks[rock.artists[4].id]
    for track in explicit:
        track.explicit = True
    db.commit()
    look(db, blend, dispatched)
    keys = {r.recording_key for r in found(db, blend)}
    for artist in (hidden, dismissed, blocked, vetoed):
        assert not keys & ids(rock.tracks[artist.id]), artist.name
    assert not keys & ids(explicit)  # somebody here may not hear explicit music
    assert keys & ids(rock.tracks[rock.artists[5].id])


def test_hidden_artists_of_people_who_dont_share_them_stay_their_own(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    blend, rock, ana = duo["blend"], duo["rock"], duo["ana"]
    db.add(RecommendationHide(user_id=ana.id, entity_type="artist", entity_id=rock.artists[0].id))
    db.commit()
    h.share(db, blend, ana, artists=False)
    look(db, blend, dispatched)
    assert {r.recording_key for r in found(db, blend)} & ids(rock.tracks[rock.artists[0].id])


# --- what Discover found ------------------------------------------------------------------------------------------------


def test_what_discover_found_for_someone(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    """Only what started from an artist that person shares here, and only where outside music is wanted."""
    blend, rock, ana = duo["blend"], duo["rock"], duo["ana"]
    h.set_settings(db, external_discovery=True)
    about, private, own = (external(db, f"Outside {n}", f"Band {n}") for n in range(3))
    for row, section, seed in ((about, "because", rock.artists[0].name), (private, "because", "Secret Singer"),
                               (own, "new_for_you", None)):  # fmt: skip
        db.add(DiscoveryCandidate(user_id=ana.id, recording_id=row.id, section=section, seed=seed, score=0.8,
                                  providers=["deezer"]))  # fmt: skip
    db.commit()
    look(db, blend, dispatched)
    assert not [r for r in found(db, blend) if r.recording_key.startswith("x:")]
    blend.rules = {**(blend.rules or {}), "external_discoveries": True}
    db.commit()
    look(db, blend, dispatched)
    outside = [r for r in found(db, blend) if r.recording_key.startswith("x:")]
    assert [r.external_recording_id for r in outside] == [about.id]
    assert (outside[0].source, outside[0].reason) == ("deezer", "discovery")
    assert outside[0].sources["seed"]["label"] == rock.artists[0].name
    assert "Secret" not in str([r.sources for r in found(db, blend)])


# --- outside ------------------------------------------------------------------------------------------------------------


class Stand(sources.Source):
    """A provider that knows bands like any band."""

    def __init__(self, id: str = "deezer", name: str = "Deezer", broken: bool = False) -> None:
        super().__init__(id=id, name=name)
        self.broken, self.asked = broken, []

    def similar_artists(self, name: str, limit: int = 10) -> list[sources.ExtArtist]:
        self.asked.append(name)
        if self.broken:
            self.errors.append("timeout")
            return []
        return [sources.ExtArtist(name=f"Like {name} {n}", provider=self.id) for n in range(3)]

    def top_tracks(self, artist: sources.ExtArtist, limit: int = 5) -> list[ExternalTrack]:
        return [self._track(f"{artist.name} hit {n}", artist.name) for n in range(limit)]

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        self.asked.append(genre)
        return (
            []
            if self.broken
            else [self._track(f"{genre} classic {n}", f"{genre} band {n}") for n in range(3)]
        )

    def _track(self, title: str, artist: str) -> ExternalTrack:
        return ExternalTrack(provider=self.id, id=title, title=title, artists=[artist], duration_ms=200_000)


@pytest.fixture
def stand(db: Session, duo: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[sources.Source]:
    h.set_settings(db, external_discovery=True)
    duo["blend"].rules = {"external_discoveries": True}
    db.commit()
    rows: list[sources.Source] = [Stand()]
    monkeypatch.setattr(sources, "available", lambda db, allowed=None: rows)
    return rows


def test_one_search_outside_a_day(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, stand: list[Any]
) -> None:
    blend = duo["blend"]
    look(db, blend, dispatched)
    outside = [r for r in found(db, blend) if r.source == "deezer"]
    assert len(outside) >= 10 and all(r.external_recording_id and r.reason == "discovery" for r in outside)
    asked = list(stand[0].asked)
    assert set(asked) <= {
        *(a.name for a in duo["rock"].artists),
        "rock music",
    }  # names of artists and genres, nothing else
    assert "rock music" in asked and len(asked) <= discover.SEEDS + discover.GENRES
    genre = next(r for r in outside if (r.title or "").startswith("rock music classic"))
    assert genre.sources["seed"]["kind"] == "genre" and len(genre.sources["members"]) == 2
    look(db, blend, dispatched)
    assert stand[0].asked == asked  # once a day


def test_outside_music_that_is_in_the_library(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, stand: list[Any]
) -> None:
    artist = f"Like {duo['rock'].artists[0].name} 0"
    here = h.song(db, f"{artist} hit 0", artist=artist)
    here.search_text = f"{here.title} {artist}".lower()  # (the scanner writes it: matching looks there)
    db.commit()
    look(db, duo["blend"], dispatched)
    row = next(r for r in found(db, duo["blend"]) if r.title == here.title)
    assert (row.recording_key, row.track_id, row.source) == (f"t:{here.id}", here.id, "library")


def test_a_provider_that_doesnt_answer(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, stand: list[Any]
) -> None:
    stand.insert(0, Stand("broken", "Broken FM", broken=True))
    job = look(db, duo["blend"], dispatched)
    assert [w["code"] for w in job.result["warnings"]] == ["provider_unavailable:Broken FM"]
    assert any(r.source == "deezer" for r in found(db, duo["blend"]))


def test_artists_somebody_hid_arent_brought_in_from_outside(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, stand: list[Any]
) -> None:
    name = f"Like {duo['rock'].artists[0].name} 0"
    db.add(
        DiscoveryFeedback(user_id=duo["ben"].id, subject="artist", subject_key=name.lower(), action="hide")
    )
    db.commit()
    look(db, duo["blend"], dispatched)
    assert not [r for r in found(db, duo["blend"]) if r.artist == name]


def test_outside_search_is_off_for_the_server(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, stand: list[Any]
) -> None:
    h.set_settings(db, external_discovery=False)
    job = look(db, duo["blend"], dispatched)
    assert stand[0].asked == [] and [w["code"] for w in job.result["warnings"]] == ["external_off"]


# --- when ----------------------------------------------------------------------------------------------------------------


def test_after_a_playlist_at_most_once_a_day(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    from tests.blend_generation_helpers import generate

    blend = duo["blend"]
    generate(db, blend, dispatched)
    generate(db, blend, dispatched)
    searches = db.scalars(select(BlendJob).where(BlendJob.kind == "discover")).all()
    assert len(searches) == 1 and searches[0].status == "completed"


@pytest.mark.parametrize("case", ["leaves", "shares less"])
def test_people_who_leave_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """What was found with their taste isn't stored; the search starts over."""
    from sonara.db.session import session_scope
    from sonara.models import BlendMember
    from sonara.services.blend import consent, members

    blend_id, ben_id = duo["blend"].id, h.member(db, duo["blend"], duo["ben"]).id
    real, done = discover._Finder.choose, []

    def choose(self: Any, rows: Any) -> Any:
        out = real(self, rows)
        if not done:
            done.append(True)
            with session_scope() as other:
                theirs, row = other.get_one(Blend, blend_id), other.get_one(BlendMember, ben_id)
                if case == "leaves":
                    members.erase(other, theirs, row)
                else:
                    choices = consent.current(row)
                    for switch in ("artists", "tracks", "genres"):
                        setattr(choices.sharing, switch, False)
                    consent.change(other, theirs, row, choices)
        return out

    monkeypatch.setattr(discover._Finder, "choose", choose)
    job = discover.look(db, duo["blend"])
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert (job.status, job.waiting_for) == ("waiting", "people")  # (a playlist made meanwhile finds its own)
    assert str(ben_id) not in str([r.sources for r in found(db, duo["blend"])])
    jobs.wake(db, job)
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    rows = found(db, duo["blend"])
    assert job.status == "completed" and rows
    assert str(ben_id) not in str([r.sources for r in rows])


def test_old_ones_go(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend, now, liked = duo["blend"], utcnow(), duo["jazz"].all[0]

    def add(name: str, days: int, key: str | None = None, **values: Any) -> BlendDiscovery:
        row = BlendDiscovery(blend_id=blend.id, recording_key=key or f"s:{uuid.uuid4().hex}", title=name,
                             source="library", reason="exploration", sources={}, score=0.5,
                             first_shown_at=now - timedelta(days=days), **{"status": "new", **values})  # fmt: skip
        db.add(row)
        db.flush()
        return row

    add("old", 90)
    add("old, but somebody said something", 90, f"t:{liked.id}", track_id=liked.id)
    add("rejected", 400, status="rejected")
    add("requested", 400, status="requested")
    add("loved", 90, everyone_liked_at=now)
    add("recent", 3)
    db.commit()
    vote(db, blend, duo["ana"], liked, "like")
    look(db, blend, dispatched)
    left = {r.title for r in found(db, blend)}
    assert "old" not in left
    assert {"old, but somebody said something", "rejected", "requested", "loved", "recent"} <= left


# --- the routes ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def shown(app: Any, db: Session, duo: dict[str, Any]) -> dict[str, Any]:
    """Three discoveries: one in the library, one outside, one explicit outside."""
    blend, now = duo["blend"], utcnow()
    here = duo["jazz"].all[0]
    away, loud = external(db, "Away"), external(db, "Loud", "Loud Band", explicit=True)
    away.release_year, away.preview_url = 1999, "https://example.org/away.mp3"
    ana = h.member(db, blend, duo["ana"])
    rows = []
    for n, (key, row) in enumerate(((f"t:{here.id}", here), (f"x:{away.id}", away), (f"x:{loud.id}", loud))):
        rows.append(
            BlendDiscovery(blend_id=blend.id, recording_key=key, track_id=here.id if n == 0 else None,
                           external_recording_id=row.id if n else None, title=row.title, artist="Somebody",
                           source="library" if n == 0 else "deezer", reason="similar_artist", score=0.9 - n / 10,
                           sources={"members": [str(ana.id)], "seed": {"kind": "artist", "id": str(
                               duo["rock"].artists[0].id), "label": "rock 0"}}, status="new",
                           first_shown_at=now)
        )  # fmt: skip
    db.add_all(rows)
    db.commit()
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    h.join(db, blend, cleo)
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in ("ana", "ben", "cleo")}
    return {**duo, "duo_jazz": here, "rows": rows, "api": apis, "url": f"{BLENDS}/{blend.id}/discoveries", "away": away, "loud": loud,
            "cleo": cleo}  # fmt: skip


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _error(response: Any, status: int, code: str | None = None) -> Any:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


def test_the_list(db: Session, shown: dict[str, Any]) -> None:
    ben, blend = shown["api"]["ben"], shown["blend"]
    blend.voting = {**blend.voting, "rule": "majority", "applies_to": "discoveries"}
    db.commit()
    vote(db, blend, shown["ana"], shown["duo_jazz"], "like")
    vote(db, blend, shown["ben"], shown["duo_jazz"], "love")
    body = _ok(ben.get(shown["url"]))
    assert [i["key"] for i in body["items"]] == [r.recording_key for r in shown["rows"]]
    here, away, _ = body["items"]
    assert here["playable"] and here["track"]["title"] == shown["rows"][0].title and here["outside"] is None
    assert here["source"] == {"id": "library", "label": "Your library"}
    assert here["votes"] == {"state": "open", "likes": 2, "dislikes": 0, "eligible": 3}
    assert here["status"] == "new" and not here["in_playlist"] and not here["saved"]
    assert "Ana" in here["reason"]["text"] or here["reason"]["people"]
    assert (
        not away["playable"] and away["reference"]["title"] == "Away" and away["source"]["label"] == "Deezer"
    )
    assert away["outside"]["year"] == 1999 and away["outside"]["preview_url"].endswith("away.mp3")
    assert body["hidden"] == 0 and body["job"] is None and not body["can_reject"]
    first = _ok(ben.get(shown["url"], params={"limit": 1}))
    assert len(first["items"]) == 1 and first["next_cursor"]
    rest = _ok(ben.get(shown["url"], params={"limit": 5, "cursor": first["next_cursor"]}))
    assert [i["id"] for i in (*first["items"], *rest["items"])] == [str(r.id) for r in shown["rows"]]
    _error(ben.get(shown["url"], params={"cursor": "bm9uc2Vuc2U"}), 400)
    _error(ben.get(shown["url"], params={"status": "whatever"}), 422)


def test_restricted_people_see_less(shown: dict[str, Any]) -> None:
    body = _ok(shown["api"]["cleo"].get(shown["url"]))
    assert len(body["items"]) == 2 and body["hidden"] == 1
    assert "Loud" not in str(body)
    secret = f"{shown['url']}/{shown['rows'][2].id}"
    _error(shown["api"]["cleo"].post(f"{secret}/save"), 404)
    _error(shown["api"]["cleo"].post(f"{secret}/reject", json={"for_blend": False, "for_me": True}), 404)


def test_turning_one_down(db: Session, shown: dict[str, Any]) -> None:
    ana, ben, url = shown["api"]["ana"], shown["api"]["ben"], shown["url"]
    one = f"{url}/{shown['rows'][1].id}"
    _error(ben.post(f"{one}/reject"), 403)  # participants vote; whoever approves decides
    assert _ok(ana.post(f"{one}/reject")) == {"id": str(shown["rows"][1].id), "status": "rejected"}
    db.expire_all()
    assert shown["blend"].dirty_reasons == ["feedback"]
    assert len(_ok(ben.get(url))["items"]) == 2
    turned_down = _ok(ben.get(url, params={"status": "rejected"}))["items"]
    assert [i["status"] for i in turned_down] == ["rejected"]
    _error(ben.delete(f"{one}/reject"), 403)
    assert _ok(ana.delete(f"{one}/reject"))["status"] == "new"
    _error(ana.post(f"{url}/{uuid.uuid4()}/reject"), 404)
    _error(ana.post(f"{one}/reject", json={"for_blend": False}), 422)


def test_where_one_veto_is_enough_everyone_may_turn_one_down(db: Session, shown: dict[str, Any]) -> None:
    shown["blend"].voting = {"rule": "any"}
    db.commit()
    body = _ok(shown["api"]["ben"].get(shown["url"]))
    assert body["can_reject"]
    _ok(shown["api"]["ben"].post(f"{shown['url']}/{shown['rows'][0].id}/reject"))
    h.member(db, shown["blend"], shown["cleo"]).role = "viewer"
    db.commit()
    _error(shown["api"]["cleo"].post(f"{shown['url']}/{shown['rows'][1].id}/reject"), 403)


def test_only_for_me(db: Session, shown: dict[str, Any]) -> None:
    """A person's own feedback isn't the Blend's, and the other way round (spec 57.14)."""
    ben, mine = shown["api"]["ben"], {"for_blend": False, "for_me": True}
    _ok(ben.post(f"{shown['url']}/{shown['rows'][0].id}/reject", json=mine))
    _ok(ben.post(f"{shown['url']}/{shown['rows'][1].id}/reject", json=mine))
    db.expire_all()
    assert {r.status for r in shown["rows"]} == {"new"} and not shown["blend"].dirty_reasons
    hidden = db.scalars(select(RecommendationHide).where(RecommendationHide.user_id == shown["ben"].id)).one()
    assert hidden.entity_id == shown["rows"][0].track_id
    said = db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == shown["ben"].id)).one()
    assert (said.subject, said.subject_key, said.action) == (
        "recording",
        str(shown["away"].id),
        "not_interested",
    )
    _ok(shown["api"]["ana"].post(f"{shown['url']}/{shown['rows'][1].id}/reject"))
    assert not db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == shown["ana"].id)).all()


def test_saving_for_later(db: Session, shown: dict[str, Any]) -> None:
    ben, url = shown["api"]["ben"], shown["url"]
    saved = _ok(ben.post(f"{url}/{shown['rows'][1].id}/save"))
    row = db.get_one(WishlistItem, uuid.UUID(saved["wishlist_item_id"]))
    assert (row.user_id, row.recording_id) == (shown["ben"].id, shown["away"].id)
    assert _ok(ben.get(url))["items"][1]["saved"]
    assert not _ok(shown["api"]["ana"].get(url))["items"][1]["saved"]  # nobody else learns of it
    _error(ben.post(f"{url}/{shown['rows'][0].id}/save"), 409)


def test_looking_now(db: Session, shown: dict[str, Any], dispatched: Dispatched) -> None:
    ana, ben, url = shown["api"]["ana"], shown["api"]["ben"], shown["url"]
    _error(ben.post(url), 403)
    body = _ok(ana.post(url), 202)
    assert body["job"]["kind"] == "discover" and body["job"]["yours"]
    assert _ok(ana.post(url), 202)["job"]["id"] == body["job"]["id"]
    assert _ok(ben.get(url))["job"]["status"] == "queued"
    h.run_jobs_inline(dispatched)
    assert _ok(ben.get(url))["job"] is None
    late = _error(ana.post(url), 409, "blend_refresh_too_soon")
    assert late["details"]["retry_at"]
    shown["blend"].status = "archived"
    db.commit()
    _error(ana.post(url), 409, "blend_archived")


def test_every_source_has_a_name() -> None:
    from sonara.services.blend import discoveries

    assert discoveries._source("lastfm") == "Last.fm"
    for name in ("library", "deezer", "listenbrainz", "musicbrainz", "gone-module"):
        assert discoveries._source(name) not in ("", name)
    assert set(discoveries.OPEN) | {"rejected"} == set(registry.DISCOVERY_STATUSES)
