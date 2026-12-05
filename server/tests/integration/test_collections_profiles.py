"""Sonara Collections (Phase 35, B2): reusable profiles — the official examples (read-only), personal and system
profiles, the server's limits, portable export without ids or secrets, imports that arrive for review and can't
bypass the server's limits, templates, applying a profile, and deleting one in use."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Album, Artist, Collection, CollectionProfile, FollowedArtist, User
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.test_collections_monitoring import turn_on

pytestmark = pytest.mark.integration
BASE = "/api/v1/collection-profiles"


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, Any]:
    admin = complete_setup(client)
    for name, role in (("sam", "user"), ("lea", "library_manager")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    return {"admin": admin}


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


def test_official_profiles_are_listed_first_and_read_only(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    sam_c, sam = _as(app, "sam")
    try:
        items = sam.get(BASE).json()["items"]
        # Phase 37: the spec's nine monitoring profiles first (§53.29), then the two Collections examples
        assert [p["official_key"] for p in items] == ["casual_listener", "release_day_collector", "audiophile",
                                                     "discography_collector", "nightcore_enthusiast",
                                                     "music_video_collector", "independent_explorer",
                                                     "minimal_storage", "cloud_streaming", "album_collector",
                                                     "completionist"]  # fmt: skip
        assert all(p["official"] and p["scope"] == "system" and not p["editable"] for p in items)
        audiophile = next(p for p in items if p["official_key"] == "audiophile")
        assert (
            "Sonara Quality" in audiophile["description"]
            and audiophile["settings"]["quality"]["lossless"] is True
        )
        assert sam.patch(f"{BASE}/{audiophile['id']}", json={"name": "Mine"}).status_code == 403
        assert sam.delete(f"{BASE}/{audiophile['id']}").status_code == 403
        # listing again doesn't make copies
        assert len(sam.get(BASE).json()["items"]) == 11
        assert len(list(db.scalars(select(CollectionProfile)))) == 11
        options = sam.get(f"{BASE}/options").json()
        assert {m["mode"] for m in options["modes"]} == {"manual", "selected", "studio", "existing", "future", "full",
                                                         "completionist", "custom"}  # fmt: skip
        assert {"key": "karaoke", "label": "Karaoke"} in options["presets"]
        assert any(f["id"] == "release_year" for f in options["fields"]) and len(options["events"]) == 14
        assert options["limits"]["max_acquisitions_per_week"] == 40 and "album" in options["release_types"]
        assert any(v["slug"] == "nightcore" for v in options["versions"])
    finally:
        sam_c.__exit__(None, None, None)


def test_personal_and_system_profiles_within_the_servers_limits(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    sam_c, sam = _as(app, "sam")
    lea_c, lea = _as(app, "lea")
    try:
        r = sam.post(
            BASE,
            json={
                "name": "Weekend",
                "settings": {"mode": "studio", "exclusions": {"presets": ["live_albums"]}},
            },
        )
        assert r.status_code == 201, r.text
        mine = r.json()
        assert (
            mine["scope"] == "personal"
            and mine["editable"]
            and mine["settings"]["exclusions"] == {"presets": ["live_albums"]}
        )
        r = sam.post(
            BASE,
            json={"name": "Too much", "settings": {"max_acquisitions_per_week": 500, "min_confidence": 0.6}},
        )
        assert r.status_code == 422
        assert set(r.json()["error"]["details"]["fields"]) == {
            "settings.max_acquisitions_per_week",
            "settings.min_confidence",
        }
        assert sam.post(BASE, json={"name": "X", "settings": {"password": "secret"}}).status_code == 422
        assert sam.post(BASE, json={"name": "Shared", "scope": "system", "settings": {}}).status_code == 403
        r = lea.post(BASE, json={"name": "House rules", "scope": "system", "settings": {"mode": "full"}})
        assert r.status_code == 201 and r.json()["scope"] == "system"
        system_id = r.json()["id"]
        # everyone sees system profiles; personal ones stay private
        assert system_id in [p["id"] for p in sam.get(BASE).json()["items"]]
        assert mine["id"] not in [p["id"] for p in lea.get(BASE).json()["items"]]
        assert lea.get(f"{BASE}/{mine['id']}").status_code == 404
        assert sam.patch(f"{BASE}/{system_id}", json={"name": "Nope"}).status_code == 403
        r = sam.patch(f"{BASE}/{mine['id']}", json={"name": "Weekends", "settings": {"mode": "full"}})
        assert (
            r.status_code == 200
            and r.json()["name"] == "Weekends"
            and r.json()["settings"] == {"mode": "full"}
        )
        assert sam.delete(f"{BASE}/{mine['id']}").status_code == 204
        assert sam.get(f"{BASE}/{mine['id']}").status_code == 404
    finally:
        sam_c.__exit__(None, None, None)
        lea_c.__exit__(None, None, None)


def test_export_carries_no_server_ids_and_import_waits_for_review(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    turn_on(people["admin"])
    band = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(band)
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        location = str(uuid.uuid4())
        created = sam.post(BASE, json={"name": "Cloud", "description": "Mine", "settings": {
            "mode": "full", "acquisition_mode": "wishlist", "storage": {"location_id": location, "replicate": True},
            "exclusions": {"artist_ids": [str(band.id)], "presets": ["karaoke"]}}}).json()  # fmt: skip
        exported = sam.get(f"{BASE}/{created['id']}/export").json()
        assert exported["format"] == "sonara-collection-profile" and exported["format_version"] == 1
        assert (
            location not in str(exported)
            and str(band.id) not in str(exported)
            and created["id"] not in str(exported)
        )
        assert exported["settings"]["exclusions"] == {"presets": ["karaoke"]}
        content = {**exported, "settings": {**exported["settings"], "acquisition_mode": "auto",
                                            "max_acquisitions_per_week": 9999, "sparkle": True}}  # fmt: skip
        r = sam.post(f"{BASE}/import", json={"content": content, "name": "Imported"})
        assert r.status_code == 201, r.text
        profile, review = r.json()["profile"], r.json()["review"]
        assert profile["name"] == "Imported" and profile["needs_review"] and profile["origin"] == "import"
        assert profile["settings"]["acquisition_mode"] == "suggest"
        assert profile["settings"]["storage"]["replicate"] is False
        assert profile["settings"]["max_acquisitions_per_week"] == 40  # lowered to the server's weekly limit
        assert {i["field"] for i in review["turned_off"]} == {"acquisition_mode", "storage.replicate"}
        assert [i["field"] for i in review["limited"]] == ["max_acquisitions_per_week"]
        assert [i["field"] for i in review["ignored"]] == ["sparkle"]
        assert (
            sam.post(f"{BASE}/import", json={"content": {**content, "format": "sonara-flow"}}).status_code
            == 422
        )
        assert (
            sam.post(f"{BASE}/import", json={"content": {**content, "format_version": 9}}).status_code == 422
        )
        # a profile waiting for review can't be used yet
        r = sam.post(f"{BASE}/{profile['id']}/apply", json={"artist_ids": [str(band.id)], "album_ids": [],
                                                              "collection_ids": [], "library": False})  # fmt: skip
        assert r.status_code == 409
        r = sam.post(f"/api/v1/artists/{band.id}/monitor", json={"profile_id": profile["id"]})
        assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "profile_needs_review"
        reviewed = sam.patch(f"{BASE}/{profile['id']}", json={"reviewed": True}).json()
        assert reviewed["needs_review"] is False and reviewed["reviewed_at"]
        # an imported profile can't be edited past the server's limits either
        r = sam.patch(
            f"{BASE}/{profile['id']}",
            json={"settings": {**profile["settings"], "max_acquisitions_per_week": 41}},
        )
        assert r.status_code == 422
    finally:
        sam_c.__exit__(None, None, None)


def test_profile_templates_import_for_review(app: Any, people: dict[str, Any], db: Session) -> None:
    from sonara.services import templates
    from sonara.services.collections import profiles

    sam = db.scalar(select(User).where(User.username == "sam"))
    assert sam is not None
    content = {"format": profiles.FORMAT, "format_version": 1, "name": "Shared", "settings": {
        "mode": "completionist", "acquisition_mode": "ask"}}  # fmt: skip
    manifest = templates.validate({"id": "io.example.completist", "kind": "collection_profile", "name": "Completist",
                                   "version": "1.0.0", "content": content})  # fmt: skip
    applied = templates.apply(db, sam, manifest)
    db.commit()
    assert applied["kind"] == "collection_profile" and applied["review"]["needs_review"] is True
    profile = db.get(CollectionProfile, uuid.UUID(applied["profile_id"]))
    assert profile is not None and profile.origin == "template" and profile.needs_review
    assert profile.settings["acquisition_mode"] == "suggest" and profile.owner_id == sam.id
    from sonara.core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        templates.validate({"id": "io.example.bad", "kind": "collection_profile", "name": "Bad", "version": "1.0.0",
                            "content": {"format": "nope"}})  # fmt: skip


def test_apply_a_profile_and_delete_one_in_use(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    band = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(band)
    db.flush()
    record = Album(title="Record", title_normalized="record", album_artist_id=band.id)
    db.add(record)
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        pid = sam.post(
            BASE, json={"name": "Future only", "settings": {"mode": "future", "notify": False}}
        ).json()["id"]
        custom = sam.post("/api/v1/collections", json={"kind": "custom", "name": "Mix"}).json()["id"]
        r = sam.post(f"{BASE}/{pid}/apply", json={"artist_ids": [str(band.id), str(uuid.uuid4())],
                                                  "album_ids": [str(record.id)], "collection_ids": [custom],
                                                  "library": True})  # fmt: skip
        assert r.status_code == 200, r.text
        assert [(i["kind"], i["ok"]) for i in r.json()["items"]] == [("artist", True), ("artist", False),
                                                                    ("album", True), ("collection", True)]  # fmt: skip
        assert r.json()["library"] is True
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert got["monitored"] and got["settings"]["mode"] == {"value": "future", "source": "profile"}
        prefs = sam.get("/api/v1/me/collection-preferences").json()
        assert prefs["default_profile_id"] == pid
        assert db.get(Collection, uuid.UUID(custom)).profile_id == uuid.UUID(pid)  # type: ignore[union-attr]
        release = sam.get(f"/api/v1/albums/{record.id}/monitoring").json()
        assert release["monitored"] and release["profile_id"] == pid
        assert sam.get(f"{BASE}/{pid}").json()["used_by"] == {"artists": 1, "collections": 3}
        # deleting it: the artist keeps being monitored with what's inherited now
        assert sam.delete(f"{BASE}/{pid}").status_code == 204
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert got["monitored"] and got["profile"] is None and got["settings"]["mode"]["source"] == "server"
        follow = db.scalar(select(FollowedArtist).where(FollowedArtist.artist_id == band.id))
        db.refresh(follow)
        assert follow is not None and follow.monitoring == "full" and follow.profile_id is None
    finally:
        sam_c.__exit__(None, None, None)
