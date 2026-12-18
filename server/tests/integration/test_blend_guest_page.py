"""Sonara Blend (Phase 42): what a guest without an account sees and enters (``services/blend/guest_page.py``), and what they
must never learn: people, ids, files, what is hidden, and whether something is in the library."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendFeedback, BlendSuggestion, Genre
from sonara.services.blend.taste import exchange
from sonara.services.blend.taste.document import GuestInput
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.blend_guests_helpers import Visitor, artwork, error, link, ok, party

pytestmark = pytest.mark.integration


@pytest.fixture
def place(app: Any, db: Session) -> dict[str, Any]:
    """Ana and Ben have a Blend with a playlist of two library tracks and one from outside; Gwen is a guest."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    ada = h.make_artist(db, "Ada")
    album = h.make_album(db, "First album", ada)
    one = h.song(db, "One", artist=ada, album=album, featured=["Bo"], genres=["Rock"], file=True)
    two = h.song(db, "Two", artist="Cy", remote=True)
    cover = artwork(db, album)
    outside = h.make_external(db, "Far", ["Dee"], "Elsewhere")
    blend = party(db, ana, ben)
    visitor = Visitor(app)
    ok(visitor.join(link(db, blend)), 201)
    me = visitor.member_id(db)
    h.snapshot(db, blend, [h.entry(one, members=[me, h.member(db, blend, ben)]),
                           h.entry(two, members=[h.member(db, blend, ana)]), h.entry(outside, "discovery")])  # fmt: skip
    _clean(db, blend)
    return {"ana": ana, "ben": ben, "blend": blend, "visitor": visitor, "one": one, "two": two, "outside": outside,
            "cover": cover, "ada": ada, "album": album}  # fmt: skip


def _rule(db: Session, blend: Blend, rule: str, applies_to: str = "suggestions") -> None:
    blend.voting = {**blend.voting, "rule": rule, "applies_to": applies_to}
    db.commit()


def _clean(db: Session, blend: Blend) -> None:
    blend.dirty_since, blend.dirty_reasons = None, []
    db.commit()


def _tracks(visitor: Visitor) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = ok(visitor.get("/me/tracks"))["items"]
    return found


def _given(db: Session, visitor: Visitor) -> GuestInput:
    return GuestInput.model_validate(visitor.row(db).taste)


def _dirty(db: Session, blend: Blend) -> list[str]:
    db.refresh(blend)
    return list(blend.dirty_reasons or [])


# --- what they see --------------------------------------------------------------------------------------------------


def test_the_playlist(place: dict[str, Any]) -> None:
    one, two, far = _tracks(place["visitor"])
    assert (one["title"], [a["name"] for a in one["artists"]], one["album"], one["duration_ms"]) == (
        "One", ["Ada", "Bo"], "First album", 200_000)  # fmt: skip
    assert one["for_you"] and not two["for_you"] and one["rating"] is None
    assert one["cover"].startswith(f"/api/v1/public/artwork/{place['cover'].id}?sig=")
    # something that isn't in the library looks like any other track without a cover
    assert far["title"] == "Far" and far["artists"][0]["name"] == "Dee" and far["album"] == "Elsewhere"
    assert set(far) == set(two) and far["cover"] is None and two["cover"] is None
    assert len(far["artists"][0]["ref"]) == len(two["artists"][0]["ref"]) == len(far["ref"]) == 24
    assert ok(place["visitor"].get("/me"))["blend"]["cover"] == [one["cover"]]


def test_pages_of_the_playlist(place: dict[str, Any]) -> None:
    visitor = place["visitor"]
    first = ok(visitor.get("/me/tracks?limit=2"))
    assert [t["title"] for t in first["items"]] == ["One", "Two"] and first["next"] == 2
    rest = ok(visitor.get("/me/tracks?limit=2&after=2"))
    assert [t["title"] for t in rest["items"]] == ["Far"] and rest["next"] is None
    assert ok(visitor.get("/me/tracks?after=99")) == {"items": [], "next": None}
    for bad in ("limit=0", "limit=201", "after=-1", "after=x"):
        error(visitor.get(f"/me/tracks?{bad}"), 422)


def test_before_the_first_playlist(app: Any, db: Session) -> None:
    visitor = Visitor(app)
    ok(visitor.join(link(db, party(db, h.make_user(db, "ana")))), 201)
    assert ok(visitor.get("/me/tracks")) == {"items": [], "next": None}
    me = ok(visitor.get("/me"))
    assert me["playlist_at"] is None and me["blend"]["cover"] == []


def test_nothing_leaks(place: dict[str, Any], app: Any, db: Session) -> None:
    """Every answer a guest can get, searched for everything that isn't theirs to know."""
    blend, visitor = place["blend"], place["visitor"]
    _rule(db, blend, "unanimous")
    ben = h.member(db, blend, place["ben"])
    three = h.song(db, "Three", artist="Ada")
    v.suggest(db, blend, ben, three, note="Ben wrote this note")
    v.say(db, blend, place["ana"], three, "love")
    blend.description = "Only for members"
    db.commit()
    token = link(db, blend)
    ref = _tracks(visitor)[0]["ref"]
    answers = [
        visitor.invitation(token), visitor.get("/me"), visitor.get("/me/options"), visitor.get("/me/tracks"),
        visitor.get("/me/votes"), visitor.patch("/me", json={"name": "Gus"}),
        visitor.patch("/me/music", json={"artists": [{"name": "Ada"}], "genres": ["rock"]}),
        visitor.post("/me/music/import", json={"text": "Ada - One\nNobody - Nothing"}),
        visitor.put("/me/ratings", json={"ref": ref, "rating": 5}),
        visitor.put("/me/ratings", json={"ref": "x" * 24, "rating": 5}),
        visitor.get("/me/votes"), Visitor(app).join(token, "Gil"),
    ]  # fmt: skip
    text = "\n".join(a.text + str(dict(a.headers)) for a in answers).casefold()
    assert "three" in text and "garden party" in text
    ids = [blend.id, blend.current_snapshot_id, ben.id, visitor.member_id(db), place["ana"].id, place["ben"].id,
           h.member(db, blend, place["ana"]).id, place["one"].id, place["two"].id, three.id, place["ada"].id,
           place["album"].id, place["outside"].id, place["one"].primary_audio_file_id]  # fmt: skip
    for secret in (*map(str, ids), "ana", "ben", "note", "members", "flac", "stream", "format", "codec", "playable",
                   "available", "unavailable", "remote", "hidden", "library", "eligible", "likes", "restrict",
                   "/blend-test/", "session"):  # fmt: skip
        assert str(secret) not in text, secret
    assert "set-cookie" not in text


def test_the_owners_restrictions_apply_to_guests(place: dict[str, Any], db: Session) -> None:
    blend, visitor = place["blend"], place["visitor"]
    loud = h.song(db, "Loud", explicit=True)
    gone = h.song(db, "Gone")
    h.snapshot(db, blend, [h.entry(loud), h.entry(place["two"]), h.entry(gone)])
    assert [t["title"] for t in _tracks(visitor)] == ["Loud", "Two", "Gone"]
    ref = _tracks(visitor)[0]["ref"]
    place["ana"].restrictions = {"hide_explicit": True}
    db.delete(gone)
    db.commit()
    body = ok(visitor.get("/me/tracks"))
    assert [t["title"] for t in body["items"]] == ["Two"] and set(body) == {
        "items",
        "next",
    }  # not a word about it
    error(visitor.put("/me/ratings", json={"ref": ref, "rating": 5}), 404)


def test_a_blend_without_explicit_tracks_shows_guests_none(place: dict[str, Any], db: Session) -> None:
    """Also while the playlist still has one from before the rule."""
    blend = place["blend"]
    h.snapshot(db, blend, [h.entry(h.song(db, "Loud", explicit=True)), h.entry(place["two"])])
    blend.rules = {**blend.rules, "content": {**blend.rules.get("content", {}), "explicit": "clean_only"}}
    db.commit()
    assert [t["title"] for t in _tracks(place["visitor"])] == ["Two"]


def test_covers_the_owner_may_not_see_stay_hidden(place: dict[str, Any], app: Any, db: Session) -> None:
    place["one"].explicit = True
    place["ana"].restrictions = {"hide_explicit": True}
    db.commit()
    assert ok(place["visitor"].get("/me"))["blend"]["cover"] == []
    assert ok(Visitor(app).invitation(link(db, place["blend"])))["cover"] == []
    own = artwork(db)
    place["blend"].artwork_id = own.id
    db.commit()
    assert str(own.id) in ok(place["visitor"].get("/me"))["blend"]["cover"][0]


def test_options_are_the_same_whatever_the_library_has(place: dict[str, Any], db: Session) -> None:
    visitor = place["visitor"]
    before = ok(visitor.get("/me/options"))
    h.genre(db, "Grandmother's polka", parent="Rock")
    h.song(db, "Four", genres=["Very own genre"], languages=["tlh"], year=1850)
    assert ok(visitor.get("/me/options")) == before
    slugs = {g["slug"]: g for g in before["genres"]}
    assert len(slugs) > 40 and slugs["rock"]["parent"] is None
    assert any(g["parent"] == "rock" for g in before["genres"])
    assert (
        before["decades"][0] == 1900
        and before["decades"][-1] <= utcnow().year
        and "en" in before["languages"]
    )


# --- what they enter ------------------------------------------------------------------------------------------------


def test_choosing(place: dict[str, Any], db: Session) -> None:
    blend, visitor = place["blend"], place["visitor"]
    ada = _tracks(visitor)[0]["artists"][0]
    answers = {"discovery": "new", "energy": "calm", "versions": "any", "explicit": "clean",
               "decades": [1990, 1980, 1990], "languages": ["ja", "en"]}  # fmt: skip
    me = ok(visitor.patch("/me/music", json={"artists": [ada, {"name": " The  Unknowns "}, {"name": "the unknowns"}],
                                             "genres": ["rock", "jazz", "rock"], "answers": answers}))  # fmt: skip
    music = me["music"]
    assert [a["name"] for a in music["artists"]] == ["Ada", "The Unknowns"] and music["genres"] == [
        "rock",
        "jazz",
    ]
    assert music["answers"] == {**answers, "decades": [1980, 1990], "languages": ["en", "ja"]}
    given = _given(db, visitor)
    assert given.artists[0].id == place["ada"].id and given.artists[1].id is None
    assert {g.slug for g in db.scalars(select(Genre).where(Genre.id.in_(given.genres)))} == {"rock", "jazz"}
    assert _dirty(db, blend) == ["join"]  # their first music: as if they joined now
    # parts that aren't sent stay; sending the same again changes nothing
    _clean(db, blend)
    again = ok(visitor.patch("/me/music", json={"artists": music["artists"]}))
    assert again["music"] == music and _given(db, visitor) == given and _dirty(db, blend) == []
    ok(visitor.patch("/me/music", json={"genres": []}))
    assert _given(db, visitor).genres == [] and len(_given(db, visitor).artists) == 2
    assert _dirty(db, blend) == ["taste"]


def test_a_typed_artist_gets_no_hint(place: dict[str, Any], db: Session) -> None:
    """The library has Ada and doesn't have Zed: the answers for both are alike, also with made-up references."""
    visitor = place["visitor"]
    for ref in (None, "x" * 24, str(place["ada"].id)):
        answers = []
        for name in ("Ada", "Zed"):
            response = visitor.patch("/me/music", json={"artists": [{"name": name, "ref": ref}]})
            assert _given(db, visitor).artists[0].id is None
            answers.append(ok(response)["music"])
        assert [a["artists"][0]["name"] for a in answers] == ["Ada", "Zed"]
        assert len(answers[0]["artists"][0]["ref"]) == len(answers[1]["artists"][0]["ref"])
        assert {k: v for k, v in answers[0].items() if k != "artists"} == {
            k: v for k, v in answers[1].items() if k != "artists"}  # fmt: skip


def test_a_chosen_artist_stays_when_the_playlist_moves_on(place: dict[str, Any], db: Session) -> None:
    visitor = place["visitor"]
    ada = _tracks(visitor)[0]["artists"][0]
    ok(visitor.patch("/me/music", json={"artists": [ada]}))
    h.snapshot(db, place["blend"], [h.entry(place["two"])])
    stored = ok(visitor.get("/me"))["music"]["artists"]
    ok(visitor.patch("/me/music", json={"artists": [*stored, {"name": "Bo"}]}))
    assert [a.id for a in _given(db, visitor).artists] == [place["ada"].id, None]


@pytest.mark.parametrize(
    "body",
    [
        {"genres": ["no-such-genre"]},
        {"genres": ["very-own-genre"]},  # in the library, not one of Sonara's own
        {"genres": ["rock"] * 31},
        {"artists": [{"name": "x"}] * 51},
        {"artists": [{"name": "x" * 201}]},
        {"artists": [{"name": "\u200b\u202e"}]},
        {"artists": [{"name": "Ada", "id": str(uuid.uuid4())}]},
        {"answers": {"decades": [1985]}},
        {"answers": {"decades": [2990]}},
        {"answers": {"decades": ["1980"]}},
        {"answers": {"languages": ["tlh"]}},
        {"answers": {"languages": ["en"] * 21}},
        {"answers": {"energy": "furious"}},
        {"answers": {"mood": "sad"}},
        {"ratings": [{"key": "t:1", "rating": 5}]},
        {"document": {}},
        {"clear": ["everything"]},
    ],
)
def test_only_what_is_offered(place: dict[str, Any], db: Session, body: dict[str, Any]) -> None:
    h.song(db, "Four", genres=["Very own genre"])
    before = _given(db, place["visitor"])
    error(place["visitor"].patch("/me/music", json=body), 422)
    assert _given(db, place["visitor"]) == before


def test_markup_stays_text(place: dict[str, Any], db: Session) -> None:
    visitor = place["visitor"]
    names = [
        "<script>alert(1)</script>",
        "I <3 You",
        "A\x00B\x1b[31m",
        "Line\nbreak",
        "&lt;b&gt;",
        "\u202eevil",
    ]
    ok(visitor.patch("/me/music", json={"artists": [{"name": n} for n in names]}))
    stored = [a.name for a in _given(db, visitor).artists]
    assert stored == ["<script>alert(1)</script>", "I <3 You", "A B [31m", "Line break", "<b>", "evil"]
    assert ok(visitor.get("/me"))["music"]["artists"][1]["name"] == "I <3 You"
    assert visitor.get("/me").headers["content-type"] == "application/json"
    assert visitor.get("/me").headers["x-content-type-options"] == "nosniff"


# --- lists ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("Ada - One\n\n2. Cy - Two\n# a comment\nThree by Dee\nJust a title", [
            ("One", "Ada"), ("Two", "Cy"), ("Three", "Dee"), ("Just a title", None)]),
        ("\ufeffTrack Name,Artist Name(s),Album Name,Track URI\nOne,\"Ada, Bo\",First,spotify:track:x\nTwo,Cy,,\n", [
            ("One", "Ada, Bo"), ("Two", "Cy")]),
        ("title;artist\nEins;Ada\n", [("Eins", "Ada")]),
        ("#EXTM3U\n#EXTINF:200,Ada - One\nC:\\Users\\gwen\\Music\\one.mp3\n/home/gwen/Cy - Two.flac\n", [
            ("One", "Ada"), ("Two", "Cy")]),
    ],
)  # fmt: skip
def test_lists(place: dict[str, Any], db: Session, text: str, wanted: list[tuple[str, str | None]]) -> None:
    body = ok(place["visitor"].post("/me/music/import", json={"text": text}))
    assert (body["kind"], body["tracks"], body["skipped"]) == ("list", len(wanted), 0)
    assert [(t.title, t.artist) for t in _given(db, place["visitor"]).tracks] == wanted
    assert body["me"]["music"]["list_tracks"] == len(wanted)
    assert "gwen" not in json.dumps(place["visitor"].row(db).taste)  # no path, no address


def test_a_list_is_cut_at_500_rows(place: dict[str, Any], db: Session) -> None:
    visitor = place["visitor"]
    rows = [f"Ada - Song {n}" for n in range(520)]
    body = ok(visitor.post("/me/music/import", json={"text": "\n".join([*rows[:10], *rows])}))
    assert (body["tracks"], body["skipped"]) == (500, 30)
    ok(visitor.post("/me/music/import", json={"text": "Cy - Two"}))  # replaces, never piles up
    assert [t.title for t in _given(db, visitor).tracks] == ["Two"]
    ok(visitor.patch("/me/music", json={"clear": ["list"]}))
    assert _given(db, visitor).empty


@pytest.mark.parametrize(
    "text",
    [
        "   \n ",
        "https://open.spotify.com/playlist/37i9dQZF1DX",
        "https://evil.example/a\nhttp://127.0.0.1:8000/b",
        '{"format": "something else"}',
        '{"playlists": []}',
        "[1, 2]",
        "[" * 100_000,
        "{",
        "title,artist\n,Ada\n",
        'title,artist\n"' + "x" * 140_000 + '",Ada\n',
    ],
    ids=["blank", "address", "addresses", "other", "spotify", "array", "deep", "broken", "no titles", "huge cell"],
)  # fmt: skip
def test_what_isnt_a_list(place: dict[str, Any], db: Session, text: str) -> None:
    found = error(place["visitor"].post("/me/music/import", json={"text": text}), 422)
    assert list(found["details"]["fields"]) == ["text"] and "evil" not in str(found)
    assert _given(db, place["visitor"]).empty


def test_hostile_rows_are_only_text(place: dict[str, Any], db: Session) -> None:
    text = "<img src=x onerror=alert(1)> - <script>x</script>\n=cmd|' /C calc'!A0 - \x1b]0;title\x07Song\n../../etc/passwd"
    ok(place["visitor"].post("/me/music/import", json={"text": text}))
    tracks = _given(db, place["visitor"]).tracks
    assert [(t.title, t.artist) for t in tracks] == [
        ("<script>x</script>", "<img src=x onerror=alert(1)>"),
        ("]0;title Song", "=cmd|' /C calc'!A0"),
        ("../../etc/passwd", None),  # a title like any other: nothing ever opens it
    ]


def test_a_taste_profile(place: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """BT's ``exchange.parse`` decides what is accepted; its answer is stored, not what was sent."""
    visitor, seen = place["visitor"], []

    def parse(data: bytes | str) -> dict[str, Any]:
        seen.append(data)
        return {"artists": [{"name": "Ada", "weight": 0.5}]}

    monkeypatch.setattr(exchange, "parse", parse)
    sent = json.dumps({"format": "sonara-taste-profile", "version": 1, "extra": "<b>"})
    body = ok(visitor.post("/me/music/import", json={"text": sent}))
    assert body["kind"] == "profile" and body["me"]["music"]["profile"] and seen == [sent]
    assert _given(db, visitor).document == {"artists": [{"name": "Ada", "weight": 0.5}]}
    ok(visitor.patch("/me/music", json={"clear": ["profile"]}))
    assert _given(db, visitor).document is None


# --- ratings and votes ----------------------------------------------------------------------------------------------


def _reactions(db: Session) -> list[tuple[str, str, bool]]:
    db.expire_all()
    return [
        (f.recording_key, f.value, f.anonymous)
        for f in db.scalars(select(BlendFeedback).order_by(BlendFeedback.id))
    ]


def test_rating_tracks(place: dict[str, Any], db: Session) -> None:
    blend, visitor, key = place["blend"], place["visitor"], f"t:{place['one'].id}"
    ref = _tracks(visitor)[0]["ref"]
    with h.recorded_signals() as sent:
        ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 5}), 204)
    assert (
        sent.of("feedback_changed")[0].recording_key == key and not sent.of("feedback_changed")[0].anonymous
    )
    assert _tracks(visitor)[0]["rating"] == 5 and _reactions(db) == [(key, "love", False)]
    row = db.scalars(select(BlendFeedback)).one()
    assert (row.title, row.artist, row.track_id) == ("One", "Ada, Bo", place["one"].id)
    assert _dirty(db, blend) == ["feedback", "taste"]  # the first thing they say about their music
    _clean(db, blend)
    for rating, value in ((4, "like"), (2, "dislike"), (1, "dislike")):
        ok(visitor.put("/me/ratings", json={"ref": ref, "rating": rating}), 204)
        assert _reactions(db) == [(key, value, False)]
    assert _dirty(db, blend) == ["feedback"]
    _clean(db, blend)
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 1}), 204)
    assert _dirty(db, blend) == []  # as it was
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 3}), 204)
    assert _reactions(db) == [] and _given(db, visitor).ratings[0].rating == 3
    assert visitor.row(db).next_ratings is None  # with a name everything counts at once
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": None}), 204)
    assert _given(db, visitor).ratings == [] and _tracks(visitor)[0]["rating"] is None
    for bad in ({"ref": ref}, {"ref": ref, "rating": 0}, {"ref": ref, "rating": 6}, {"ref": ref, "rating": "5"},
                {"ref": ref, "rating": True}, {"key": key, "rating": 5}):  # fmt: skip
        error(visitor.put("/me/ratings", json=bad), 422)
    for unknown in ("x" * 24, key[:40], "é"):
        error(visitor.put("/me/ratings", json={"ref": unknown, "rating": 5}), 404)


def test_ratings_count_as_votes_only_where_guests_vote(place: dict[str, Any], db: Session) -> None:
    visitor, blend = place["visitor"], place["blend"]
    ref = _tracks(visitor)[0]["ref"]
    blend.permissions = {**blend.permissions, "guest": {"vote": False}}
    db.commit()
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 5}), 204)
    assert _reactions(db) == [] and len(_given(db, visitor).ratings) == 1
    assert ok(visitor.get("/me/votes")) == {"can_vote": False, "items": []}
    error(visitor.put("/me/votes", json={"ref": ref, "vote": "approve"}), 409, "conflict")


def test_a_rating_from_when_guests_could_vote_isnt_left_behind(place: dict[str, Any], db: Session) -> None:
    """The owner takes the guests' vote away; what they rate from then on replaces what they said before."""
    visitor, blend = place["visitor"], place["blend"]
    ref = _tracks(visitor)[0]["ref"]
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 5}), 204)
    blend.permissions = {**blend.permissions, "guest": {"vote": False}}
    db.commit()
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 1}), 204)
    assert _reactions(db) == [] and _given(db, visitor).ratings[0].rating == 1


@pytest.mark.parametrize("rule", ["host", "off"])
def test_guests_arent_offered_a_vote_that_decides_nothing(
    place: dict[str, Any], db: Session, rule: str
) -> None:
    """Where the host decides, or nobody votes, a guest has nothing to approve. Their ratings still say what they like."""
    visitor, blend = place["visitor"], place["blend"]
    blend.voting = {
        **blend.voting,
        "applies_to": "everything",
        **({"rule": "host"} if rule == "host" else {"enabled": False}),
    }
    db.commit()
    assert not ok(visitor.get("/me"))["can_vote"] and not ok(visitor.invitation(link(db, blend)))["votes"]
    assert ok(visitor.get("/me/votes")) == {"can_vote": False, "items": []}
    ref = _tracks(visitor)[0]["ref"]
    told = error(visitor.put("/me/votes", json={"ref": ref, "vote": "approve"}), 409, "conflict")
    assert told["message"] == "Guests can't vote in this Blend."
    ok(visitor.put("/me/ratings", json={"ref": ref, "rating": 5}), 204)
    assert [value for _, value, _ in _reactions(db)] == (["love"] if rule == "host" else [])


def test_what_a_guest_without_a_name_rates_waits(place: dict[str, Any], app: Any, db: Session) -> None:
    """They see it at once; for the Blend it counts from the next tick on, like their votes (more in
    ``test_blend_anonymity.py``)."""
    blend = place["blend"]
    for n, choice in enumerate(({"anonymous": True}, {"attribution": False})):
        visitor = Visitor(app)
        ok(visitor.join(link(db, blend), "Gil", **choice), 201)
        _clean(db, blend)
        refs = [t["ref"] for t in _tracks(visitor)]
        with h.recorded_signals() as sent:
            ok(visitor.put("/me/ratings", json={"ref": refs[n], "rating": 1}), 204)
            ok(visitor.put("/me/ratings", json={"ref": refs[2], "rating": 3}), 204)
        assert sent.sent == [] and _dirty(db, blend) == [] and _given(db, visitor).empty
        assert [t["rating"] for t in _tracks(visitor)] == ([1, None, 3] if n == 0 else [None, 1, 3])
        assert ok(visitor.get("/me"))["music"]["ratings"] == 2
        v.run_tick(db)
        assert _dirty(db, blend) == ["feedback"]
        assert [r.rating for r in _given(db, visitor).ratings] == [1, 3]
        assert visitor.row(db).next_ratings is None
        _clean(db, blend)
        ok(visitor.put("/me/ratings", json={"ref": refs[n], "rating": 4}), 204)
        ok(visitor.patch("/me/music", json={"clear": ["ratings"]}))
        assert [r.rating for r in _given(db, visitor).ratings] == [1, 3] and _dirty(db, blend) == []
        assert ok(visitor.get("/me"))["music"]["ratings"] == 0
        v.run_tick(db)
        assert _given(db, visitor).empty and _dirty(db, blend) == ["feedback"]
    assert _reactions(db) == []


def test_a_guest_who_shows_their_name_again(place: dict[str, Any], app: Any, db: Session) -> None:
    """What waits keeps waiting, and what they do from now on counts at once, without losing either."""
    visitor = Visitor(app)
    ok(visitor.join(link(db, place["blend"]), "Gil", attribution=False), 201)
    refs = [t["ref"] for t in _tracks(visitor)]
    ok(visitor.put("/me/ratings", json={"ref": refs[0], "rating": 2}), 204)
    ok(visitor.patch("/me", json={"attribution": True}))
    ok(visitor.put("/me/ratings", json={"ref": refs[1], "rating": 5}), 204)
    assert [r.rating for r in _given(db, visitor).ratings] == [5]
    assert [t["rating"] for t in _tracks(visitor)] == [2, 5, None]
    v.run_tick(db)
    assert [r.rating for r in _given(db, visitor).ratings] == [2, 5]
    assert [(value, anonymous) for _, value, anonymous in _reactions(db)].count(("dislike", True)) == 1


def test_entering_music_says_nothing_about_ratings(place: dict[str, Any], app: Any, db: Session) -> None:
    """What a guest without a name enters marks the playlist out of date at the next tick, with the reason every held change
    has, whether or not they rated something before: neither the moment nor the reason tells."""
    blend = place["blend"]
    for rated in (False, True):
        visitor = Visitor(app)
        ok(visitor.join(link(db, blend), "Gil", anonymous=True), 201)
        blend.last_generated_at = utcnow()
        if rated:
            ok(visitor.put("/me/ratings", json={"ref": _tracks(visitor)[0]["ref"], "rating": 5}), 204)
            v.run_tick(db)
        _clean(db, blend)
        ok(visitor.patch("/me/music", json={"artists": [{"name": "Ada"}]}))
        assert _dirty(db, blend) == [], rated
        v.run_tick(db)
        assert _dirty(db, blend) == ["feedback"], rated


def test_forgetting_the_ratings(place: dict[str, Any], db: Session) -> None:
    visitor = place["visitor"]
    for track in _tracks(visitor):
        ok(visitor.put("/me/ratings", json={"ref": track["ref"], "rating": 5}), 204)
    assert len(_reactions(db)) == 3
    assert ok(visitor.patch("/me/music", json={"clear": ["ratings"]}))["music"]["ratings"] == 0
    assert _reactions(db) == [] and _given(db, visitor).empty


def test_ratings_have_a_limit(place: dict[str, Any], db: Session) -> None:
    visitor, row = place["visitor"], place["visitor"].row(db)
    old = [{"key": f"t:{uuid.uuid4()}", "rating": 4} for _ in range(500)]
    row.taste = GuestInput.model_validate({"ratings": old}).model_dump(mode="json")
    db.commit()
    ok(visitor.put("/me/ratings", json={"ref": _tracks(visitor)[0]["ref"], "rating": 5}), 204)
    kept = _given(db, visitor).ratings
    assert len(kept) == 500 and kept[0].key == old[1]["key"] and kept[-1].rating == 5  # the oldest goes


def _suggest(db: Session, blend: Blend, track: Any, **more: Any) -> BlendSuggestion:
    row = BlendSuggestion(blend_id=blend.id, recording_key=f"t:{track.id}", track_id=track.id, title=track.title,
                          artist="Ada", **more)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def test_voting(place: dict[str, Any], db: Session) -> None:
    blend, visitor = place["blend"], place["visitor"]
    _rule(db, blend, "unanimous")
    three, four, loud = h.song(db, "Three"), h.song(db, "Four"), h.song(db, "Loud", explicit=True)
    _suggest(db, blend, three, kind="version")
    _suggest(db, blend, four, closes_at=utcnow() - timedelta(minutes=1))  # its time is over
    _suggest(db, blend, loud)
    place["ana"].restrictions = {"hide_explicit": True}
    db.commit()
    votes = ok(visitor.get("/me/votes"))
    assert votes["can_vote"] and [(v["title"], v["vote"], v["outcome"], v["version"]) for v in votes["items"]] == [
        ("Three", None, "open", True)]  # fmt: skip
    assert set(votes["items"][0]) == {
        "ref",
        "title",
        "artists",
        "cover",
        "version",
        "vote",
        "outcome",
    }  # no counts
    ref = votes["items"][0]["ref"]
    with h.recorded_signals() as sent:
        ok(visitor.put("/me/votes", json={"ref": ref, "vote": "approve"}), 204)
    assert sent.names == ["feedback_changed"]
    assert [(f.aspect, f.value) for f in db.scalars(select(BlendFeedback))] == [("approval", "approve")]
    ok(visitor.put("/me/votes", json={"ref": ref, "vote": "reject"}), 204)
    assert ok(visitor.get("/me/votes"))["items"][0]["vote"] == "reject"
    error(visitor.put("/me/votes", json={"ref": ref, "vote": "veto"}), 422)
    error(visitor.put("/me/votes", json={"ref": ref}), 422)
    hidden = next(r for r in db.scalars(select(BlendSuggestion)) if r.title == "Loud")
    from sonara.services.blend import guests

    secret = guests.ref(visitor.member_id(db), "track", hidden.recording_key)
    error(visitor.put("/me/votes", json={"ref": secret, "vote": "approve"}), 404)
    # it ended with their "reject": the outcome, not how many voted how
    assert [(v["title"], v["vote"], v["outcome"]) for v in ok(visitor.get("/me/votes"))["items"]] == [
        ("Three", "reject", "out")]  # fmt: skip
    error(visitor.put("/me/votes", json={"ref": ref, "vote": "approve"}), 404)


def test_outcomes_only_of_votes_they_took_part_in(place: dict[str, Any], db: Session) -> None:
    blend, visitor = place["blend"], place["visitor"]
    _rule(db, blend, "majority")
    mine, old, theirs = h.song(db, "Mine"), h.song(db, "Old"), h.song(db, "Theirs")
    now = utcnow()
    _suggest(db, blend, mine, status="expired", decided_at=now)
    _suggest(db, blend, old, status="approved", decided_at=now - timedelta(days=3))
    _suggest(db, blend, theirs, status="approved", decided_at=now)
    for track in (mine, old):
        db.add(BlendFeedback(blend_id=blend.id, member_id=visitor.member_id(db), recording_key=f"t:{track.id}",
                             aspect="approval", value="approve"))  # fmt: skip
    db.commit()
    assert [(v["title"], v["outcome"]) for v in ok(visitor.get("/me/votes"))["items"]] == [
        ("Mine", "undecided")
    ]


def test_voting_on_the_playlist_itself(place: dict[str, Any], db: Session) -> None:
    blend, visitor = place["blend"], place["visitor"]
    _rule(db, blend, "majority")
    assert ok(visitor.get("/me/votes"))["items"] == []
    _rule(db, blend, "majority", "everything")
    items = ok(visitor.get("/me/votes"))["items"]
    assert [v["title"] for v in items] == ["One", "Two", "Far"]
    assert items[0]["ref"] == _tracks(visitor)[0]["ref"]
    ok(visitor.put("/me/votes", json={"ref": items[2]["ref"], "vote": "reject"}), 204)
    row = db.scalars(select(BlendFeedback)).one()
    assert (
        row.recording_key == f"x:{place['outside'].id}" and row.external_recording_id == place["outside"].id
    )
