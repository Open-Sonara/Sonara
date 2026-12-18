"""The routes of Insights' library pages (``api/v1/insights_library.py``): who gets what, and that every number on a page
leads to the tracks it counted."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsJob, Track, TrackSource, User
from sonara.services.insights.library import checks, snapshots, utilization
from tests import insights_helpers as h
from tests import insights_library_helpers as lib
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = f"{API}/insights"
LIBRARY = f"{URL}/library"
PAGES = (LIBRARY, f"{LIBRARY}/health", f"{LIBRARY}/utilization", f"{URL}/quality")


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch)


class Home:
    """Twelve tracks with something wrong in most of them. Ana listens, Ben too, the kid sees no explicit tracks."""

    def __init__(self, client: TestClient, app: Any, db: Session) -> None:
        self.admin = complete_setup(client)
        self.library = library = h.small_library(db)
        now = utcnow()
        for title, track in library.tracks.items():
            track.added_at = now - timedelta(days=10 if title.startswith("Gamma") else 400)
        library["Alpha 1"].track_number = library["Alpha 2"].track_number = 1
        library["Alpha 3"].track_number = 3
        library["Beta 1"].release_year = 1492
        library["Beta 2"].isrc = library["Delta 2"].isrc = "USRC17607839"
        db.add_all([TrackSource(track_id=library["Delta 1"].id, source=source, values={"isrc": isrc})
                    for source, isrc in (("embedded", "US-AAA-11-11111"), ("musicbrainz", "USBBB2222222"))])  # fmt: skip
        self.gone = h.song(db, "Gone", artist="Alpha", file=True, available=False)
        lib.set_file(db, self.gone, status="missing")
        lib.set_file(db, library["Alpha 1"], size_bytes=90 * 1024**2, codec="flac", lossless=True)
        lib.duplicates(db, 1, (library["Beta 1"], library["Beta 2"]))
        lib.quality(db, library["Alpha 1"], "below_minimum", upgrade_available=True)
        lib.quality(db, library["Alpha 2"], "no_profile")
        lib.deep_analysis(db, library["Alpha 1"], "likely_lossy_origin")
        self.users: dict[str, User] = {
            "ana": h.make_user(db, "ana"), "ben": h.make_user(db, "ben"),
            "kid": h.make_user(db, "kid", role="restricted", hide_explicit=True),
        }  # fmt: skip
        lately = now - timedelta(days=2)
        lib.played(db, self.users["ana"], {"a1": (library["Alpha 1"], 2, lately)})
        lib.played(
            db, self.users["ben"], {t: (library[t], 15, lately) for t in ("Beta 1", "Beta 2", "Delta 3")}
        )
        self.app = app

    def api(self, name: str) -> ApiClient:
        return login(TestClient(self.app), name, h.PASSWORD)


@pytest.fixture
def home(client: TestClient, app: Any, db: Session) -> Home:
    h.set_settings(db, query_rate_per_minute=600)
    return Home(client, app, db)


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _refused(response: Any, status: int = 403) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    return error


def _figures(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in page["figures"]}


def _behind(api: ApiClient, request: dict[str, Any]) -> int:
    return int(_ok(api.post(f"{URL}/items", json={**request, "limit": 1}))["total"])


# --- the pages --------------------------------------------------------------------------------------------------------


def test_what_the_library_holds(home: Home) -> None:
    page = _ok(home.api("ana").get(LIBRARY))
    assert page["state"] == "ready" and not page["live"] and page["message"] is None and page["computed_at"]
    figures = _figures(page)
    assert figures["tracks"]["value"] == 12 and figures["tracks"]["definition"] == "library_tracks"
    assert figures["different_recordings"] == {
        "key": "different_recordings", "label": "Different recordings", "value": 11, "unit": "count",
        "basis": "incomplete", "definition": "different_recordings", "of": None, "check": None, "page": None, "note": None,
        "coverage": {"key": "different_recordings", "known": 0, "total": 12, "of": "tracks", "since": None},
    }  # fmt: skip
    assert figures["duration_ms"]["value"] == 2_640_000 and figures["duration_ms"]["coverage"]["known"] == 12
    assert figures["missing_files"]["value"] == 1 and figures["added_30"]["value"] == 3
    assert figures["added_30"]["check"] == "recently_added" and figures["added_7"]["check"] is None
    assert figures["possible_duplicates"]["basis"] == "estimated"
    assert figures["duplicate_files"]["page"] is None  # comparing duplicates isn't Ana's job
    assert _figures(_ok(home.admin.get(LIBRARY)))["duplicate_files"]["page"] == "/library/duplicates"


def test_every_figure_explains_itself(home: Home) -> None:
    """A number without a value says why, a term it names is explained, and what it leads to exists."""
    known = {d["key"] for d in _ok(home.admin.get(f"{URL}/methodology"))["definitions"]}
    for path in PAGES:
        for figure in _ok(home.admin.get(path)).get("figures", []):
            assert figure["value"] is not None or figure["note"], figure
            assert figure["definition"] is None or figure["definition"] in known, figure
            assert figure["check"] is None or figure["check"] in checks.CHECKS, figure
            assert figure["of"] is None or figure["value"] is None or figure["value"] <= figure["of"], figure
            assert figure["label"], figure


def test_the_health_page(home: Home) -> None:
    api = home.api("ana")
    page = _ok(api.get(f"{LIBRARY}/health"))
    parts = {p["key"]: p for p in page["parts"]}
    assert (parts["genre"]["settled"], parts["genre"]["of"], parts["genre"]["share"]) == (9, 12, 75.0)
    counted = [p for p in page["parts"] if p["counted"]]
    assert page["score"] == pytest.approx(
        100 * sum(p["weight"] * p["settled"] for p in counted) / sum(p["weight"] * p["of"] for p in counted),
        abs=0.06,
    )
    assert [g["key"] for g in page["groups"]] == ["missing", "contradictions", "relationships", "files"]
    assert page["repairs"] == [] and not any(c["repairs"] for g in page["groups"] for c in g["checks"])
    assert page["drop_points"] == 5 and page["history"] == []
    editor = _ok(home.admin.get(f"{LIBRARY}/health"))
    offered = {r["key"]: r for r in editor["repairs"]}
    assert offered["enrich"]["path"] == "/metadata/enrichment/run" and offered["enrich"]["available"]
    for check in (c for g in editor["groups"] for c in g["checks"]):
        assert set(check["repairs"]) <= set(offered)


def test_a_part_that_is_off_says_so(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch, musicbrainz=False)
    page = _ok(home.admin.get(f"{LIBRARY}/health"))
    part = next(p for p in page["parts"] if p["key"] == "identifier")
    assert not part["counted"] and part["reason"] == "Looking up metadata on MusicBrainz is turned off."
    assert not next(r for r in page["repairs"] if r["key"] == "enrich")["available"]


def test_every_repair_is_a_route_that_exists(app: Any) -> None:
    """Insights starts nothing itself: a renamed route would leave a button that does nothing."""
    from sonara.services.insights.library.repairs import REPAIRS

    paths = {path: set(methods) for path, methods in app.openapi()["paths"].items()}
    for repair in REPAIRS.values():
        if repair.kind != "page":
            assert "post" in paths[f"{API}{repair.path}"], repair.key


def test_the_lists_have_what_was_counted(home: Home) -> None:
    api = home.admin
    health = _ok(api.get(f"{LIBRARY}/health"))
    counts = {c["key"]: c["found"] for g in health["groups"] for c in g["checks"]}
    quality = _figures(_ok(api.get(f"{URL}/quality")))
    counts.update({key: f["value"] or 0 for key, f in quality.items()})
    assert counts["same_number"] == 2 and counts["missing_files"] == 1 and counts["suspected_conversion"] == 1
    for key in checks.CHECKS:
        page = _ok(api.get(f"{LIBRARY}/items", params={"check": key}))
        assert page["total"] == len(page["items"]), key
        if key in counts:
            assert page["total"] == counts[key], key
        if page["request"] is not None:
            assert _behind(api, page["request"]) == page["total"], key
        else:
            assert key in ("missing_files", "unreadable_files")


def test_a_list_says_what_is_wrong(home: Home) -> None:
    api = home.admin

    def notes(check: str) -> dict[str, list[str]]:
        page = _ok(api.get(f"{LIBRARY}/items", params={"check": check}))
        return {i["track"]["title"]: i["notes"] for i in page["items"]}

    assert notes("same_number") == {"Alpha 1": ["“Alpha 2” is number 1, too"], "Alpha 2": ["“Alpha 1” is number 1, too"]}  # fmt: skip
    assert notes("impossible_dates") == {"Beta 1": ["The track's year is 1492"]}
    assert notes("sources_disagree") == {
        "Delta 1": ["ISRC: US-AAA-11-11111 in the file, USBBB2222222 at MusicBrainz"]
    }
    assert notes("shared_identifier")["Beta 2"] == ["The same ISRC as “Delta 2” by Delta"]
    assert notes("genre") == {f"Gamma {n}": [] for n in (1, 2, 3)}


def test_a_list_is_paged_sorted_and_narrowed(home: Home) -> None:
    api, library = home.admin, home.library
    first = _ok(api.get(f"{LIBRARY}/items", params={"check": "artwork", "sort": "title", "limit": 5}))
    assert [i["track"]["title"] for i in first["items"]] == [
        "Alpha 1",
        "Alpha 2",
        "Alpha 3",
        "Beta 1",
        "Beta 2",
    ]
    assert first["total"] == 12 and first["next_offset"] == 5 and first["sort"] == "title"
    last = _ok(api.get(f"{LIBRARY}/items",
                       params={"check": "artwork", "sort": "title", "limit": 5, "offset": 10}))  # fmt: skip
    assert [i["track"]["title"] for i in last["items"]] == ["Gamma 2", "Gamma 3"] and last[
        "next_offset"
    ] is None
    rock = str(library.genres["rock"].id)
    narrowed = _ok(api.get(f"{LIBRARY}/items", params={"check": "artwork", "genre": rock}))
    assert narrowed["total"] == 6 and _behind(api, narrowed["request"]) == 6
    album = str(library["Beta 1"].album_id)
    assert _ok(api.get(f"{LIBRARY}/items", params={"check": "artwork", "album": album}))["total"] == 3
    assert _refused(api.get(f"{LIBRARY}/items", params={"check": "nope"}), 422)["details"]["fields"]["check"]
    assert _refused(api.get(f"{LIBRARY}/items", params={"check": "genre", "sort": "nope"}), 422)
    assert _refused(api.get(f"{LIBRARY}/items", params={"check": "genre", "limit": 500}), 422)


def test_the_quality_page_and_where_its_rows_lead(home: Home) -> None:
    page = _ok(home.admin.get(f"{URL}/quality"))
    figures = _figures(page)
    assert figures["below_quality"]["value"] == 1 and figures["below_quality"]["basis"] == "incomplete"
    assert figures["below_quality"]["coverage"]["known"] == 1  # the only track with a profile
    assert figures["suspected_conversion"]["value"] == 1 and figures["suspected_conversion"]["of"] == 1
    assert page["analysis"] == {
        "tracks": 12,
        "analyzed": 1,
        "not_analyzed": 11,
        "failed": 0,
        "scanning": False,
    }
    assert page["recordings"]["count"] == page["files"]["count"] == 12
    assert page["files"]["duration_ms"] is None  # nobody read these files' length: not known isn't 0
    led = 0
    rows = [(r, "recordings") for d in page["recordings"]["distributions"] for r in d["rows"]]
    rows += [(r, "files") for d in page["files"]["distributions"] for r in d["rows"]]
    rows += [(r, "compliance") for r in page["compliance"]] + [(r, "tiers") for r in page["tiers"]]
    rows += [(r, "authenticity") for kind in page["authenticity"] for r in kind["rows"]]
    for row, where in rows:
        assert _behind(home.admin, row["request"]) == row["count"], (where, row)
        led += 1
    assert led > 30
    assert sum(r["count"] for r in page["compliance"]) == 12


def test_quality_without_a_profile_or_an_analysis_says_so(client: TestClient, db: Session) -> None:
    admin = complete_setup(client)
    h.small_library(db)
    page = _ok(admin.get(f"{URL}/quality"))
    figures = _figures(page)
    assert figures["below_quality"]["value"] is None and "profile" in figures["below_quality"]["note"]
    assert figures["upgrade_available"]["value"] == 0
    assert figures["quality_not_analyzed"]["value"] == 12
    assert page["analysis"]["analyzed"] == 0


def test_what_one_person_uses(home: Home) -> None:
    page = _ok(home.api("ana").get(f"{LIBRARY}/utilization"))
    figures = _figures(page)
    assert figures["played"]["value"] == 1 and figures["played"]["of"] == 12
    assert figures["large_rarely_played"]["value"] == 1
    assert figures["large_rarely_played_bytes"]["value"] == 90 * 1024**2
    assert page["recording"] and page["known_since"] is None and page["downloads"]["total"] == 0
    assert [w["share"] for w in page["downloads"]["within"]] == [None, None, None]
    api = home.api("ana")
    for suggestion in page["suggestions"]:
        assert suggestion["tracks"] == _behind(api, suggestion["request"]), suggestion["key"]
    for figure in (f for f in figures.values() if f["check"] and f["unit"] == "count"):
        listed = _ok(api.get(f"{LIBRARY}/items", params={"check": figure["check"]}))
        if figure["key"] != "artists_never_heard":  # that counts artists, its list has their tracks
            assert listed["total"] == figure["value"], figure["key"]


def test_the_pages_of_an_empty_library(client: TestClient) -> None:
    admin = complete_setup(client)
    assert _figures(_ok(admin.get(LIBRARY)))["tracks"]["value"] == 0
    health = _ok(admin.get(f"{LIBRARY}/health"))
    assert health["score"] is None and all(p["share"] is None for p in health["parts"])
    assert _ok(admin.get(f"{URL}/quality"))["recordings"]["count"] == 0
    page = _ok(admin.get(f"{LIBRARY}/utilization"))
    assert _figures(page)["played"]["value"] == 0 and page["suggestions"] == []


def test_time_machine_off_leaves_its_parts_out(home: Home, db: Session) -> None:
    from sonara.services.timemachine import preferences

    api = home.api("ana")
    assert _ok(api.get(f"{LIBRARY}/utilization"))["forgotten"] is not None
    preferences.update(db, home.users["ana"], {"enabled": False})
    db.commit()
    page = _ok(api.get(f"{LIBRARY}/utilization"))
    assert page["forgotten"] is None and page["missing"] is None


# --- who sees what ----------------------------------------------------------------------------------------------------


def test_permissions(home: Home) -> None:
    ana = home.api("ana")
    for method, path in (
        ("get", f"{LIBRARY}/duplicates?kind=artists"), ("get", f"{LIBRARY}/utilization/server"),
        ("post", f"{LIBRARY}/check"),
    ):  # fmt: skip
        _refused(getattr(ana, method)(path))
        _ok(getattr(home.admin, method)(path), 202 if method == "post" else 200)
    kid = home.api("kid")
    if not home.users["kid"].has_permission("quality.use"):
        _refused(kid.get(f"{URL}/quality"))
        _refused(kid.get(f"{LIBRARY}/items", params={"check": "below_quality"}))
        groups = _ok(kid.get(f"{LIBRARY}/health"))["groups"]
        assert "quality" not in [g["key"] for g in groups]


def test_somebody_with_restrictions_sees_their_part(home: Home) -> None:
    kid = home.api("kid")
    page = _ok(kid.get(LIBRARY))
    assert page["live"] and _figures(page)["tracks"]["value"] == 11
    assert _figures(page)["duplicate_files"]["value"] is None and _figures(page)["duplicate_files"]["note"]
    health = _ok(kid.get(f"{LIBRARY}/health"))
    assert health["live"] and health["tracks"] == 11 and health["history"] == []
    listed = _ok(kid.get(f"{LIBRARY}/items", params={"check": "artwork"}))
    assert listed["total"] == 11 and "Delta 3" not in str(listed)
    assert _figures(_ok(kid.get(f"{LIBRARY}/utilization")))["played"]["of"] == 11


def test_nobody_sees_what_somebody_else_plays(home: Home) -> None:
    """Ben played "Beta 1", "Beta 2" and "Delta 3" fifteen times each. Neither Ana nor the administrator can tell."""
    ana = home.api("ana")
    for api in (ana, home.admin):
        assert _ok(api.get(f"{LIBRARY}/items", params={"check": "frequently_played"}))["total"] == 0
        for item in _ok(api.get(f"{LIBRARY}/items", params={"check": "artwork"}))["items"]:
            assert item["plays"] == (2 if api is ana and item["track"]["title"] == "Alpha 1" else 0)
            assert (item["last_played_at"] is not None) == (item["plays"] > 0)
    assert _ok(home.api("ben").get(f"{LIBRARY}/items", params={"check": "frequently_played"}))["total"] == 3
    server = _ok(home.admin.get(f"{LIBRARY}/utilization/server"))
    assert server["enough"] is False and server["figures"] == [] and server["people"] is None
    assert server["downloads"] is None and "Fewer than 3 people" in server["message"]


def test_what_anybody_plays_is_rounded_numbers_without_lists(
    home: Home, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.played(db, home.users["kid"], {"k": (home.library["Alpha 1"], 1, utcnow())})
    monkeypatch.setattr(utilization, "FEWEST", 10)  # the library has 12 tracks
    server = _ok(home.admin.get(f"{LIBRARY}/utilization/server"))
    assert server["enough"] and server["people"] == 3 and "5 %" in server["rounding"]
    figures = _figures(server)
    assert figures["played"]["value"] == 5 and figures["never_played"]["value"] == 7  # exactly 4 and 8
    assert figures["played"]["basis"] == "estimated"
    assert figures["albums_opened"]["value"] is None and "one person" in figures["albums_opened"]["note"]
    assert all(f["check"] is None and f["definition"] in ("used_by_anybody", None) for f in figures.values())
    assert "got_never_played" not in figures and "suggestions" not in server


def test_an_api_key_reads_its_owners_pages(home: Home, app: Any) -> None:
    token = _ok(home.admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}), 201)
    bare, headers = TestClient(app), {"Authorization": f"Bearer {token['token']}"}
    for path in (LIBRARY, f"{LIBRARY}/health", f"{LIBRARY}/utilization"):
        _ok(bare.get(path, headers=headers))
    assert _ok(bare.get(f"{LIBRARY}/health", headers=headers))["repairs"] == []
    listed = _ok(bare.get(f"{LIBRARY}/items", params={"check": "same_number"}, headers=headers))
    assert listed["total"] == 2 and listed["repairs"] == []
    for path in (f"{URL}/quality", f"{LIBRARY}/utilization/server", f"{LIBRARY}/duplicates?kind=albums"):
        assert _refused(bare.get(path, headers=headers))["details"] == {"api_key": True}
    assert bare.post(f"{LIBRARY}/check", headers=headers).status_code == 403


# --- doing something about it -----------------------------------------------------------------------------------------


def test_check_again(home: Home, db: Session, dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    accepted = _ok(home.admin.post(f"{LIBRARY}/check"), 202)
    again = _ok(home.admin.post(f"{LIBRARY}/check"), 202)
    assert accepted["job"]["id"] == again["job"]["id"]
    page = _ok(home.admin.get(f"{LIBRARY}/health"))
    assert page["counting"] and page["state"] == "ready"  # what is known already stays
    assert h.run_jobs_inline(dispatched) == ["completed"]
    page = _ok(home.admin.get(f"{LIBRARY}/health"))
    assert not page["counting"] and [d["day"] for d in page["history"]] == [utcnow().date().isoformat()]
    assert page["history"][0]["score"] == page["score"] and page["history"][0]["comparable"]


def test_a_large_library_that_was_never_counted(
    home: Home, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshots, "SMALL", 3)
    ana = home.api("ana")
    for path in (LIBRARY, f"{LIBRARY}/health", f"{URL}/quality"):
        page = _ok((home.admin if path.endswith("quality") else ana).get(path))
        assert page["state"] == "counting" and page["counting"] and "being counted" in page["message"], path
    assert len(list(db.scalars(InsightsJob.__table__.select()))) == 1
    db.execute(delete(InsightsJob))
    db.commit()


def test_duplicate_artists_and_albums(home: Home, db: Session) -> None:
    h.song(db, "One more", artist="Al-pha")
    found = _ok(home.admin.get(f"{LIBRARY}/duplicates", params={"kind": "artists"}))
    (group,) = found["groups"]
    assert group["reason"] == "spelling" and [e["name"] for e in group["entries"]] == ["Alpha", "Al-pha"]
    assert group["entries"][0]["tracks"] == 6 and found["total"] == 1 and found["next_offset"] is None
    assert _ok(home.admin.get(f"{LIBRARY}/duplicates", params={"kind": "albums"}))["groups"] == []
    assert _refused(home.admin.get(f"{LIBRARY}/duplicates", params={"kind": "songs"}), 422)
    assert _ok(home.admin.get(f"{LIBRARY}/health"))["same_artists"] == 1


def test_a_playlist_of_a_suggestion_leaves_nothing_out(home: Home, db: Session) -> None:
    """What ``request`` says is what a playlist or an export is made of."""
    page = _ok(home.api("ana").get(f"{LIBRARY}/utilization"))
    artists = next(s for s in page["suggestions"] if s["key"] == "explore_artists")
    items = _ok(home.api("ana").post(f"{URL}/items", json={**artists["request"], "limit": 100}))["items"]
    assert {i["title"] for i in items} == {f"{a} {n}" for a in ("Beta", "Gamma") for n in (1, 2, 3)}
    assert db.get(Track, home.library["Beta 1"].id) is not None
