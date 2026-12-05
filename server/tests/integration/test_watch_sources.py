"""Sonara Watch (Phase 37) sources and targets (WS) with a database: monitoring targets (CRUD, caps, idempotence,
privacy between people), one shared reference per watched thing with per-person matches, label releases through the
catalog's store functions, composition versions found and validated, credit roles (opt-in roles, compilations apart,
collaborators proposed and never monitored), discovery searches (capped, at most once per interval), announcement
feeds (sanitized items, SSRF refused, conditional requests, malicious XML) and a community module's target type end
to end."""

from __future__ import annotations

import copy
import json
import socket
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    CollectionHistory,
    Composition,
    ExternalCatalogReference,
    ExternalRecording,
    FollowedArtist,
    MonitoringTarget,
    RecordingArtistCredit,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
    WishlistItem,
)
from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
)
from sonara.services import settings
from sonara.services.watch import clock, collaborations, compositions, feeds, targets
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"

LABEL = "11111111-1111-4111-8111-111111111111"
LABEL2 = "11111111-1111-4111-8111-222222222222"
ANA = "33333333-3333-4333-8333-333333333333"  # the monitored artist
RIO = "44444444-4444-4444-8444-444444444444"  # a collaborator
MO = "55555555-5555-4555-8555-555555555555"  # an older collaborator
VARIOUS = collaborations.VARIOUS_ARTISTS


def _mbid(n: int) -> str:
    return f"{n:08d}-0000-4000-8000-000000000000"


# --- fakes --------------------------------------------------------------------------------------------------------


class Budget:
    """A request budget: ``n`` requests in all."""

    def __init__(self, n: int = 100) -> None:
        self.n = n
        self.spent: Counter[str] = Counter()

    def spend(self, provider: str, n: int = 1) -> bool:
        if self.n < n:
            return False
        self.n -= n
        self.spent[provider] += n
        return True

    def left(self, provider: str) -> int:
        return self.n

    def blocked(self, provider: str) -> bool:
        return False

    @property
    def empty(self) -> bool:
        return self.n <= 0


def _group(mbid: str, title: str, date: str, kind: str = "album", owner: str = "Ana Vale",
           secondary: tuple[str, ...] = ()) -> ExternalCollection:  # fmt: skip
    return ExternalCollection("musicbrainz", "release_group", mbid, title, owner=owner, release_date=date,
                              release_type=kind, secondary_types=list(secondary))  # fmt: skip


def _release(
    mbid: str, group: str, title: str, date: str, kind: str = "album", owner: str = "Ana Vale"
) -> ExternalCollection:
    return ExternalCollection("musicbrainz", "album", mbid, title, owner=owner, release_date=date, release_type=kind,
                              release_group_id=group)  # fmt: skip


class FakeMusicBrainz(Provider):
    """MusicBrainz's answers for labels, credits and searches; every request is counted in ``calls``."""

    id = "musicbrainz"
    name = "MusicBrainz"
    capabilities = frozenset(
        {Capability.LABEL_RELEASES, Capability.CATALOG_SEARCH, Capability.RELEASE_GROUPS}
    )

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.labels = {LABEL: "Night Label", LABEL2: "Day Label"}
        self.releases: list[ExternalCollection] = []
        self.groups: dict[str, ExternalCollection] = {}
        self.relations: list[dict[str, Any]] = []
        self.appearances: list[dict[str, Any]] = []
        self.found_groups: list[ExternalCollection] = []

    def ops(self, name: str) -> int:
        return sum(1 for c in self.calls if c[0] == name)

    def get_label(self, mbid: str) -> dict[str, Any]:
        self.calls.append(("get_label", mbid))
        if mbid not in self.labels:
            raise NotFoundError("no such label")
        return {"id": mbid, "name": self.labels[mbid], "country": "DE", "type": "Original Production"}

    def search_labels(self, q: str, *, limit: int = 10) -> list[dict[str, Any]]:
        self.calls.append(("search_labels", q))
        return [
            {"id": k, "name": v, "country": "DE"}
            for k, v in self.labels.items()
            if q.casefold() in v.casefold()
        ]

    def label_releases(self, label: str, *, since: str | None = None, limit: int = 100,
                       offset: int = 0) -> tuple[list[ExternalCollection], int]:  # fmt: skip
        self.calls.append(("label_releases", label, since, offset))
        return [copy.deepcopy(r) for r in self.releases[offset : offset + limit]], len(self.releases)

    def release_group_info(self, mbid: str) -> ExternalCollection:
        self.calls.append(("release_group_info", mbid))
        if mbid not in self.groups:
            raise NotFoundError("gone")
        return copy.deepcopy(self.groups[mbid])

    def artist_relations(self, mbid: str) -> list[dict[str, Any]]:
        self.calls.append(("artist_relations", mbid))
        return list(self.relations)

    def artist_appearances(self, mbid: str, *, limit: int = 100,
                           offset: int = 0) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
        self.calls.append(("artist_appearances", mbid, offset))
        return [copy.deepcopy(a) for a in self.appearances[offset : offset + limit]], len(self.appearances)

    def search_release_groups(self, query: str, *, limit: int = 100,
                              offset: int = 0) -> tuple[list[ExternalCollection], int]:  # fmt: skip
        self.calls.append(("search_release_groups", query))
        return [copy.deepcopy(g) for g in self.found_groups], len(self.found_groups)


class FakeVersions(Provider):
    """A track search that answers every query with the same results (the version check sorts them out)."""

    id = "vfake"
    name = "Versions"
    capabilities = frozenset({Capability.TRACK_SEARCH})

    def __init__(self, tracks: list[ExternalTrack]) -> None:
        self.tracks = tracks
        self.queries: list[str] = []

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        self.queries.append(query)
        return list(self.tracks)


@pytest.fixture
def mb(monkeypatch: pytest.MonkeyPatch) -> FakeMusicBrainz:
    from sonara.providers.catalog import registry

    fake = FakeMusicBrainz()
    real = registry.get
    monkeypatch.setattr(registry, "get", lambda pid: fake if pid == "musicbrainz" else real(pid))
    return fake


@pytest.fixture
def people(app: Any, client: TestClient) -> Iterator[dict[str, ApiClient]]:
    """admin, sam and kim (role user) and rita (role restricted: no Collections)."""
    admin = complete_setup(client)
    out = {"admin": admin}
    raws: list[TestClient] = []
    for name, role in (("sam", "user"), ("kim", "user"), ("rita", "restricted")):
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
        raw = TestClient(app, base_url="http://testserver")
        raw.__enter__()
        raws.append(raw)
        out[name] = login(raw, name, f"{name}-password-1")
    yield out
    for raw in raws:
        raw.__exit__(None, None, None)


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _ref(db: Session, kind: str) -> ExternalCatalogReference:
    db.expire_all()
    rows = list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == kind)))
    assert len(rows) == 1, rows
    return rows[0]


def _create(api: ApiClient, body: dict[str, Any], status: int = 201) -> dict[str, Any]:
    r = api.post(f"{API}/watch/targets", json=body)
    assert r.status_code == status, r.text
    return dict(r.json())


def _match_titles(api: ApiClient, target_id: str) -> list[str]:
    r = api.get(f"{API}/watch/targets/{target_id}/matches")
    assert r.status_code == 200, r.text
    return sorted(m["title"] for m in r.json()["items"])


def _due(db: Session, ref: ExternalCatalogReference) -> None:
    ref.next_refresh_at = clock.now() - timedelta(seconds=1)
    db.flush()


# --- targets: CRUD, caps, privacy ---------------------------------------------------------------------------------


def test_target_crud_caps_and_privacy(people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz) -> None:
    sam, kim, rita = people["sam"], people["kim"], people["rita"]
    body = {
        "kind": "label",
        "subject": {"musicbrainz_label_id": LABEL},
        "filters": {"primary_types": ["album"]},
    }
    target = _create(sam, body)
    assert (target["kind"], target["name"], target["state"]) == ("label", "Night Label", "active")
    assert target["filters"] == {"primary_types": ["album"]} and target["reference"]["external_id"] == LABEL
    tid = target["id"]
    # one target per person and reference: asking again (or by the label's exact name) answers with it
    assert _create(sam, body)["id"] == tid
    assert _create(sam, {"kind": "label", "subject": {"name": "night label"}})["id"] == tid
    ref = _ref(db, "label")
    assert (
        ref.name == "Night Label"
        and ref.priority == targets.EXPLICIT_PRIORITY
        and ref.next_refresh_at is not None
    )
    # validation
    _create(sam, {"kind": "label", "subject": {"musicbrainz_label_id": "not-an-id"}}, 422)
    _create(
        sam,
        {"kind": "label", "subject": {"musicbrainz_label_id": "99999999-9999-4999-8999-999999999999"}},
        422,
    )
    _create(sam, {**body, "filters": {"colour": "red"}}, 422)
    _create(sam, {**body, "acquisition_mode": "auto"}, 422)  # labels find releases, not recordings to acquire
    _create(sam, {"kind": "planet", "subject": {}}, 422)
    # Collections is needed (403); someone else's target is not found (404), whatever the call
    assert rita.post(f"{API}/watch/targets", json=body).status_code == 403
    assert rita.get(f"{API}/watch/targets").status_code == 403
    for r in (kim.get(f"{API}/watch/targets/{tid}"), kim.patch(f"{API}/watch/targets/{tid}", json={"name": "Mine"}),
              kim.delete(f"{API}/watch/targets/{tid}"), kim.post(f"{API}/watch/targets/{tid}/pause"),
              kim.post(f"{API}/watch/targets/{tid}/resume"), kim.post(f"{API}/watch/targets/{tid}/refresh"),
              kim.get(f"{API}/watch/targets/{tid}/matches")):  # fmt: skip
        assert r.status_code == 404, r.text
    assert kim.get(f"{API}/watch/targets").json()["items"] == []
    # update, pause, resume, refresh
    r = sam.patch(f"{API}/watch/targets/{tid}", json={"name": "My label", "filters": {"primary_types": ["single", "ep"]},
                                                      "priority": 10})  # fmt: skip
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["filters"], r.json()["priority"]) == (
        "My label",
        {"primary_types": ["ep", "single"]},
        10,
    )
    assert sam.patch(f"{API}/watch/targets/{tid}", json={"filters": {"date_from": "soon"}}).status_code == 422
    assert _ref(db, "label").priority == targets.EXPLICIT_PRIORITY + 10
    assert sam.post(f"{API}/watch/targets/{tid}/pause").json()["state"] == "paused"
    assert _ref(db, "label").priority == 0  # nobody watches it actively
    assert sam.post(f"{API}/watch/targets/{tid}/refresh").status_code == 409
    assert sam.post(f"{API}/watch/targets/{tid}/resume").json()["state"] == "active"
    r = sam.post(f"{API}/watch/targets/{tid}/refresh")
    assert r.status_code == 202 and r.json()["job"]["kind"] == "watch_refresh", r.text
    listed = sam.get(f"{API}/watch/targets").json()["items"]
    assert [t["id"] for t in listed] == [tid] and listed[0]["matches"] == 0
    kinds = {
        k["kind"]: k for k in sam.get(f"{API}/watch/target-kinds").json()["items"] if not k["module_type"]
    }
    assert kinds["label"]["available"] is True and kinds["label"]["count"] == 1
    assert kinds["channel"]["available"] is True and kinds["channel"]["reason"] is None  # on by default
    settings.put_group(db, "watch", {"channel_feeds_enabled": False})
    db.commit()
    off = {k["kind"]: k for k in sam.get(f"{API}/watch/target-kinds").json()["items"] if not k["module_type"]}
    assert off["channel"]["available"] is False and "turned video channels off" in off["channel"]["reason"]
    settings.put_group(db, "watch", {"channel_feeds_enabled": True})
    db.commit()
    # caps: a second label over the limit is refused; a lowered cap pauses the newest (never deletes)
    second = _create(sam, {"kind": "label", "subject": {"musicbrainz_label_id": LABEL2}})
    settings.put_group(db, "watch", {"max_labels_per_user": 1})
    db.commit()
    r = sam.post(f"{API}/watch/targets", json={"kind": "label", "subject": {"musicbrainz_label_id": LABEL2},
                                               "name": "again"})  # fmt: skip
    assert r.status_code == 201 and r.json()["id"] == second["id"]  # it exists: answered as is, not a new one
    assert targets.enforce_caps(db) == 1
    db.commit()
    paused = sam.get(f"{API}/watch/targets/{second['id']}").json()
    assert paused["state"] == "paused" and paused["paused_reason"] == "cap"
    assert sam.get(f"{API}/watch/targets/{tid}").json()["state"] == "active"
    r = sam.post(f"{API}/watch/targets/{second['id']}/resume")
    assert r.status_code == 409 and "max_labels_per_user" in r.text
    # archive: gone from the list, kept as archived, revived by creating it again
    assert sam.delete(f"{API}/watch/targets/{second['id']}").status_code == 204
    assert sam.delete(f"{API}/watch/targets/{tid}").status_code == 204
    assert sam.get(f"{API}/watch/targets").json()["items"] == []
    assert {t["id"] for t in sam.get(f"{API}/watch/targets?state=archived").json()["items"]} == {
        tid,
        second["id"],
    }
    revived = _create(sam, body)
    assert revived["id"] == tid and revived["state"] == "active"
    r = sam.post(f"{API}/watch/targets", json={"kind": "label", "subject": {"musicbrainz_label_id": LABEL2}})
    assert r.status_code == 409 and "max_labels_per_user" in r.text
    # a workflow's target says so (origin flow), in the view and in its history
    kim = _user(db, "kim")
    made = targets.create(
        db, kim, {"kind": "label", "subject": {"musicbrainz_label_id": LABEL2}}, origin="flow"
    )
    db.commit()
    assert (
        made.origin == "flow"
        and people["kim"].get(f"{API}/watch/targets/{made.id}").json()["origin"] == "flow"
    )
    created = db.scalar(select(CollectionHistory).where(CollectionHistory.user_id == kim.id,
                                                        CollectionHistory.action == "target_created"))  # fmt: skip
    assert (
        created is not None
        and created.details["origin"] == "flow"
        and created.details["target_kind"] == "label"
    )


# --- labels -------------------------------------------------------------------------------------------------------


def test_target_matches_follow_the_one_visibility_rule(people: dict[str, ApiClient], db: Session) -> None:
    """``targets.allowed_events`` and ``_allowed_matches`` use the release routes' rule: a hidden library artist by
    id or by MusicBrainz id, all-explicit release groups under hide_explicit, explicit recordings only when explicit
    music is hidden; an artist only the catalog knows stays visible."""
    from sonara.services.watch import changes

    rough = Artist(name="Rough", sort_name="Rough", name_normalized="rough", musicbrainz_id=uuid.uuid4())
    db.add(rough)
    db.flush()
    track = Track(title="Loud", title_normalized="loud", available=True, search_text="loud", explicit=True)
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=rough.id, role="primary", position=0))
    explicit_group = ReleaseGroup(title="All explicit", title_key="all explicit", primary_type="album")
    db.add(explicit_group)
    db.flush()
    db.add(
        ReleaseEdition(release_group_id=explicit_group.id, title="All explicit", edition_kinds=["explicit"])
    )
    recording = ExternalRecording(title="Swear", artists=["Someone"], title_key="swear", artist_key="someone",
                                  explicit=True)  # fmt: skip
    db.add(recording)
    db.flush()

    def event(key: str, **kw: Any) -> CatalogChangeEvent:
        event_id = changes.record(db, change_type="addition", subject_kind=kw.pop("subject", "release_group"),
                                  key=key, title=key, **kw)  # fmt: skip
        found = db.get(CatalogChangeEvent, event_id)
        assert found is not None
        return found

    rows = [event("by mbid", musicbrainz_artist_id=rough.musicbrainz_id),
            event("by id", artist_id=rough.id),
            event("all explicit", release_group_id=explicit_group.id),
            event("explicit recording", subject="recording", external_recording_id=recording.id),
            event("stranger", musicbrainz_artist_id=uuid.uuid4())]  # fmt: skip
    kim = _user(db, "kim")
    assert [e.title for e in targets.allowed_events(db, kim, rows)] == [
        e.title for e in rows
    ]  # no restrictions
    kim.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.flush()
    assert [e.title for e in targets.allowed_events(db, kim, rows)] == ["stranger"]
    matches = [targets.Match(e.id, f"change:{e.id}", "announcement", e.title or "",
                             release_group_id=e.release_group_id, external_recording_id=e.external_recording_id,
                             artist_id=e.artist_id, explicit=e.title == "explicit recording") for e in rows]  # fmt: skip
    assert [m.title for m in targets._allowed_matches(db, kim, matches)] == ["stranger"]
    # restricted to some library folders only: explicit music isn't hidden, so explicit matches stay
    kim.restrictions = {"hide_explicit": False, "library_root_ids": [str(uuid.uuid4())]}
    db.flush()
    assert [m.title for m in targets._allowed_matches(db, kim, matches)] == [
        "all explicit", "explicit recording", "stranger"]  # fmt: skip


def _label_catalog(mb: FakeMusicBrainz, db: Session) -> dict[str, str]:
    today = clock.today_utc()
    recent, older = (today - timedelta(days=5)).isoformat(), (today - timedelta(days=10)).isoformat()
    ids = {
        "a": _mbid(1),
        "b": _mbid(2),
        "e": _mbid(3),
        "ra": _mbid(11),
        "rb": _mbid(12),
        "rc": _mbid(13),
        "re": _mbid(14),
    }
    mb.groups = {
        ids["a"]: _group(ids["a"], "Night Drive", recent),
        ids["b"]: _group(ids["b"], "Glow", older, "single"),
    }
    mb.releases = [_release(ids["ra"], ids["a"], "Night Drive", recent),
                   _release(ids["rc"], ids["a"], "Night Drive (Deluxe)", recent),
                   _release(ids["rb"], ids["b"], "Glow", older, "single"),
                   _release(ids["re"], ids["e"], "Old Gold (Reissue)", recent)]  # fmt: skip
    # a group the catalog already knows: its release is stored on it, the original date stays
    db.add(ReleaseGroup(title="Old Gold", title_key="old gold", primary_type="album", first_release_date="2001-03-01",
                        musicbrainz_release_group_id=uuid.UUID(ids["e"])))  # fmt: skip
    db.commit()
    return ids


def test_shared_label_reference_one_fetch_per_person_matches(
    people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.collections import catalog

    sam, kim = people["sam"], people["kim"]
    ids = _label_catalog(mb, db)
    stored: list[tuple[str, str, str]] = []
    real_group, real_release = catalog.store_release_group, catalog.store_release
    monkeypatch.setattr(catalog, "store_release_group",
                        lambda d, p, found, **kw: stored.append(("group", p, found.id)) or real_group(d, p, found, **kw))  # fmt: skip
    monkeypatch.setattr(catalog, "store_release",
                        lambda d, p, found, **kw: stored.append(("release", p, found.id)) or real_release(d, p, found, **kw))  # fmt: skip
    mine = _create(
        sam,
        {
            "kind": "label",
            "subject": {"musicbrainz_label_id": LABEL},
            "filters": {"primary_types": ["album"]},
        },
    )
    theirs = _create(kim, {"kind": "label", "subject": {"musicbrainz_label_id": LABEL}})
    assert mine["reference"] == theirs["reference"]
    budget = Budget()
    result = targets.run_due(db, budget)
    db.commit()
    assert result["checked"] == 1 and result["failed"] == 0 and result["deferred"] == 0, result
    assert mb.ops("label_releases") == 1  # one fetch for both people
    assert mb.ops("release_group_info") == 2  # the new groups only
    assert budget.spent["musicbrainz"] == 3
    # stored through the catalog's store functions (lifecycle, date history and change events apply there)
    assert ("group", "musicbrainz", ids["a"]) in stored and ("group", "musicbrainz", ids["b"]) in stored
    assert ("release", "musicbrainz", ids["re"]) in stored
    old_gold = db.scalar(select(ReleaseGroup).where(ReleaseGroup.title == "Old Gold"))
    assert old_gold is not None and old_gold.first_release_date == "2001-03-01"
    edition = db.scalar(
        select(ReleaseEdition).where(ReleaseEdition.musicbrainz_release_id == uuid.UUID(ids["ra"]))
    )
    assert edition is not None and edition.label == "Night Label"
    events = list(db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.source_kind == "label")))
    assert len(events) == 3 and {e.confidence for e in events} == {"catalog"}
    assert {e.title: e.is_new_release for e in events} == {
        "Night Drive": True,
        "Glow": True,
        "Old Gold": False,
    }
    # each person sees what their own filters keep
    assert _match_titles(sam, mine["id"]) == ["Night Drive", "Old Gold"]
    assert _match_titles(kim, theirs["id"]) == ["Glow", "Night Drive", "Old Gold"]
    ref = _ref(db, "label")
    assert ref.state == "ok" and ref.details["checked_through"] == clock.today_utc().isoformat()
    assert ref.next_refresh_at is not None and ref.next_refresh_at > clock.now() + timedelta(hours=23)
    sam_user, kim_user = _user(db, "sam"), _user(db, "kim")
    inbox_sam = targets.inbox_items(db, sam_user, since=None, limit=20)
    inbox_kim = targets.inbox_items(db, kim_user, since=None, limit=20)
    assert sorted(i.title for i in inbox_sam) == ["Night Drive", "Old Gold"]
    assert {i.kind for i in inbox_kim} == {"label_release"} and len(inbox_kim) == 3
    assert all(i.target_id == uuid.UUID(theirs["id"]) for i in inbox_kim)
    for row in db.scalars(select(MonitoringTarget)):
        assert row.last_matched_at is not None
    matched = list(db.scalars(select(CollectionHistory).where(CollectionHistory.action == "target_matched")))
    assert {(h.user_id, h.details["target_kind"], h.details["target_id"]) for h in matched} == {
        (sam_user.id, "label", mine["id"]), (kim_user.id, "label", theirs["id"])}  # fmt: skip
    # nothing is due again until the interval passed; a later check doesn't record the same releases twice
    assert targets.run_due(db, Budget())["checked"] == 0
    # (besides the three label events, storing "Old Gold" moved its lifecycle to released: its date passed long ago)
    lifecycle = db.scalars(
        select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "lifecycle")
    ).all()
    assert [(e.title, e.new_value) for e in lifecycle] == [("Old Gold", "released")]
    before = db.scalar(select(func.count()).select_from(CatalogChangeEvent))
    _due(db, ref)
    assert targets.check_reference(db, ref, Budget())["matched"] == 0
    assert db.scalar(select(func.count()).select_from(CatalogChangeEvent)) == before == 4
    # the person who stops watching doesn't stop the other: the reference stays as long as one target is active
    assert sam.delete(f"{API}/watch/targets/{mine['id']}").status_code == 204
    assert [t.user_id for t in targets.owners(db, _ref(db, "label"))] == [kim_user.id]


def test_label_check_defers_on_an_empty_budget(
    people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz
) -> None:
    _label_catalog(mb, db)
    target = _create(people["sam"], {"kind": "label", "subject": {"musicbrainz_label_id": LABEL}})
    ref = _ref(db, "label")
    due = ref.next_refresh_at
    assert targets.check_reference(db, ref, Budget(0)) == {
        "checked": 0,
        "matched": 0,
        "failed": 0,
        "deferred": 1,
    }
    assert mb.ops("label_releases") == 0 and ref.next_refresh_at == due
    # one request: the page, but no lookups of new groups; what's known is stored, the rest waits (never a failure)
    out = targets.check_reference(db, ref, Budget(1))
    assert out["deferred"] == 1 and out["failed"] == 0 and out["matched"] == 1, out
    assert ref.failures == 0 and ref.state != "error" and "checked_through" not in ref.details
    assert ref.next_refresh_at is not None and ref.next_refresh_at <= clock.now()
    out = targets.check_reference(db, ref, Budget())
    assert out["checked"] == 1 and out["matched"] == 2, out
    db.commit()
    assert _match_titles(people["sam"], target["id"]) == ["Glow", "Night Drive", "Old Gold"]


# --- compositions -------------------------------------------------------------------------------------------------


def test_composition_versions_found_validated_and_shared(
    people: dict[str, ApiClient], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.external_discovery import sources

    sam, kim = people["sam"], people["kim"]
    comp = Composition(title="Paper Moon", title_normalized="paper moon", original_artist_name="Ana Vale")
    db.add(comp)
    db.commit()
    fake = FakeVersions([
        ExternalTrack("vfake", "v1", "Paper Moon (Nightcore)", ["Kitsune", "Ana Vale"]),  # credits the original artist
        ExternalTrack("vfake", "v2", "Paper Moon (Cover)", ["Lou Rivers"]),  # another song with the same title?
        ExternalTrack("vfake", "v3", "Paper Moon (Ana Vale Cover)", ["Lou Rivers"]),  # names her in the title
        ExternalTrack("vfake", "v4", "Paper Moon (Acoustic)", ["Ana Vale"]),  # not a type anyone watches
        ExternalTrack("vfake", "v5", "Silver Sun (Cover)", ["Ana Vale"]),  # another song
    ])  # fmt: skip
    monkeypatch.setattr(
        compositions, "_sources", lambda _db: [sources.Source(id="vfake", name="Versions", provider=fake)]
    )
    _create(sam, {"kind": "composition", "subject": {"composition_id": str(uuid.uuid4())}}, 404)
    _create(
        sam,
        {
            "kind": "composition",
            "subject": {"composition_id": str(comp.id)},
            "filters": {"types": ["karaoke"]},
        },
        422,
    )
    mine = _create(sam, {"kind": "composition", "subject": {"composition_id": str(comp.id)},
                         "filters": {"types": ["cover", "nightcore"], "min_confidence": 0.75}})  # fmt: skip
    theirs = _create(kim, {"kind": "composition", "subject": {"composition_id": str(comp.id)},
                           "filters": {"types": ["nightcore"], "min_confidence": 0.8}, "acquisition_mode": "wishlist"})  # fmt: skip
    assert mine["name"] == "Paper Moon (Ana Vale)" and mine["reference"] == {
        "provider": "local",
        "kind": "work",
        "external_id": str(comp.id),
    }
    ref = _ref(db, "work")
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["checked"] == 1 and out["matched"] == 3, out  # sam: two versions, kim: one
    assert sorted(fake.queries) == [
        "Paper Moon cover",
        "Paper Moon nightcore",
    ]  # one search per type, for everyone
    events = {
        e.title: e
        for e in db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.source_kind == "work"))
    }
    assert set(events) == {
        "Paper Moon (Nightcore) — Kitsune, Ana Vale",
        "Paper Moon (Ana Vale Cover) — Lou Rivers",
    }
    nightcore = events["Paper Moon (Nightcore) — Kitsune, Ana Vale"]
    assert nightcore.change_type == "version" and nightcore.details["version_type"] == "nightcore"
    assert nightcore.details["match_confidence"] == 0.8 and nightcore.details["composition_id"] == str(
        comp.id
    )
    assert _match_titles(sam, mine["id"]) == sorted(events)
    assert _match_titles(kim, theirs["id"]) == ["Paper Moon (Nightcore) — Kitsune, Ana Vale"]
    # kim's target wishlists what it found (sam's only offers it)
    kim_user, sam_user = _user(db, "kim"), _user(db, "sam")
    wished = list(db.scalars(select(WishlistItem).where(WishlistItem.user_id == kim_user.id)))
    assert [w.recording_id for w in wished] == [nightcore.external_recording_id] and wished[
        0
    ].origin == "reverse"
    assert (
        db.scalar(select(func.count()).select_from(WishlistItem).where(WishlistItem.user_id == sam_user.id))
        == 0
    )
    inbox = targets.inbox_items(db, sam_user, since=None, limit=10)
    assert {i.kind for i in inbox} == {"alternative_version"} and len(inbox) == 2
    assert all(i.item_key.startswith("ext:") and "monitor_composition" in i.actions for i in inbox)
    # a second check: the answers are cached and nothing is recorded twice
    _due(db, ref)
    assert targets.check_reference(db, ref, Budget())["matched"] == 0
    assert len(fake.queries) == 2
    assert db.scalar(select(func.count()).select_from(ExternalRecording)) == 2


# --- credit roles and artist activity -----------------------------------------------------------------------------


def _appearance(group: ExternalCollection, release_id: str, credit: list[tuple[str, str]]) -> dict[str, Any]:
    release = _release(release_id, group.id, group.name, group.release_date or "", owner=group.owner or "")
    return {"group": group, "release": release, "credit": [{"id": i, "name": n} for i, n in credit]}


def test_collaborations_opt_in_roles_compilations_apart_proposals_not_monitored(
    people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz
) -> None:
    sam, kim = people["sam"], people["kim"]
    recent = (clock.today_utc() - timedelta(days=3)).isoformat()
    ana = Artist(
        name="Ana Vale", sort_name="Vale, Ana", name_normalized="ana vale", musicbrainz_id=uuid.UUID(ANA)
    )
    other = Artist(name="Lou Rivers", sort_name="Rivers, Lou", name_normalized="lou rivers")
    db.add_all([ana, other])
    db.flush()
    for title, role in (("Uploaded Mix", "uploader"), ("Night Remix", "remixer")):
        track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(), available=True)
        db.add(track)
        db.flush()
        db.add(TrackArtist(track_id=track.id, artist_id=other.id, role="primary", position=0))
        db.add(RecordingArtistCredit(track_id=track.id, artist_id=ana.id, name="Ana Vale", role=role))
    db.commit()
    mb.appearances = [
        _appearance(_group(_mbid(21), "Her Own Album", recent), _mbid(31), [(ANA, "Ana Vale")]),
        _appearance(_group(_mbid(22), "Summer Lights", recent, owner="Rio Park"), _mbid(32), [(RIO, "Rio Park")]),
        _appearance(_group(_mbid(23), "Hits 2026", recent, owner="Various Artists", secondary=("compilation",)),
                    _mbid(33), [(VARIOUS, "Various Artists")]),
        _appearance(_group(_mbid(24), "Old Duet", "2010-05-01", owner="Mo Lee"), _mbid(34), [(MO, "Mo Lee")]),
    ]  # fmt: skip
    mb.relations = [{"type": "producer", "target_type": "recording", "id": _mbid(41), "title": "Produced Song",
                     "date": recent}]  # fmt: skip
    # roles are opt-in: a credit target names at least one
    _create(sam, {"kind": "credit_role", "subject": {"artist_id": str(ana.id)}}, 422)
    _create(
        sam,
        {"kind": "credit_role", "subject": {"artist_id": str(other.id)}, "filters": {"roles": ["featured"]}},
        422,
    )
    target = _create(
        sam,
        {"kind": "credit_role", "subject": {"artist_id": str(ana.id)}, "filters": {"roles": ["featured"]}},
    )
    assert target["name"] == "Ana Vale: credits" and target["reference"]["external_id"] == ANA
    ref = _ref(db, "credits")
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["checked"] == 1 and out["matched"] == 1, out
    assert mb.ops("artist_relations") == 0  # only featured is watched: no relationship lookup
    events = {
        e.title: e
        for e in db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.source_kind == "credits"))
    }
    assert set(events) == {
        "Summer Lights",
        "Old Duet",
    }  # her own album is her discography; the compilation is apart
    assert (
        events["Old Duet"].details["offered"] is False
    )  # the first check: older credits are history, not news
    assert _match_titles(sam, target["id"]) == ["Summer Lights"]
    assert [c["title"] for c in _ref(db, "credits").details["compilations"]] == ["Hits 2026"]
    # artist activity: appearances, compilations apart, collaborators; library credits without uploader activity
    r = sam.get(f"{API}/watch/artist-activity", params={"artist_id": str(ana.id)})
    assert r.status_code == 200, r.text
    activity = r.json()
    titles = [a["title"] for a in activity["appearances"]]
    assert titles[:2] == ["Summer Lights", "Old Duet"] and "Night Remix" in titles
    assert "Uploaded Mix" not in titles and "Her Own Album" not in titles and "Hits 2026" not in titles
    assert [c["title"] for c in activity["compilations"]] == ["Hits 2026"]
    assert {c["name"] for c in activity["collaborators"]} == {"Rio Park", "Mo Lee"}
    assert activity["roles_watched"] == ["featured"] and activity["target_id"] == target["id"]
    theirs = kim.get(f"{API}/watch/artist-activity", params={"musicbrainz_artist_id": ANA}).json()
    assert theirs["target_id"] is None and theirs["roles_watched"] == [] and len(theirs["appearances"]) >= 2
    assert sam.get(f"{API}/watch/artist-activity").status_code == 422
    assert sam.get(f"{API}/watch/artist-activity", params={"artist_id": str(uuid.uuid4())}).status_code == 404
    # the Discovery Inbox: the collaboration, and its collaborator proposed (not monitored, not followed)
    sam_user = _user(db, "sam")
    items = collaborations.inbox_items(db, sam_user, since=None, limit=20)
    assert sorted((i.kind, i.title) for i in items) == [
        ("artist_proposal", "Rio Park"),
        ("collaboration", "Summer Lights"),
    ]
    proposal = next(i for i in items if i.kind == "artist_proposal")
    assert proposal.item_key == f"artist:{RIO}" and "monitor_artist" in proposal.actions
    assert db.scalar(select(func.count()).select_from(FollowedArtist)) == 0
    assert db.scalar(select(func.count()).select_from(MonitoringTarget)) == 1
    assert collaborations.inbox_items(db, _user(db, "kim"), since=None, limit=20) == []
    # opting in to another role: the next check asks for her relationships too
    r = sam.patch(
        f"{API}/watch/targets/{target['id']}", json={"filters": {"roles": ["featured", "producer"]}}
    )
    assert r.status_code == 200 and r.json()["filters"] == {"roles": ["featured", "producer"]}
    ref = _ref(db, "credits")
    _due(db, ref)
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert mb.ops("artist_relations") == 1 and out["matched"] == 1, out
    assert _match_titles(sam, target["id"]) == ["Produced Song", "Summer Lights"]


def test_a_profiles_collaboration_roles_narrow_what_a_credit_target_proposes(
    people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz
) -> None:
    """``collaboration_roles`` of the target's resolved profile: only those roles are proposed (Inbox, notifications,
    ``watch.discovery_matched``); an empty list keeps every role the target watches; one shared reference."""
    sam, kim = people["sam"], people["kim"]
    recent = (clock.today_utc() - timedelta(days=3)).isoformat()
    mb.appearances = [
        _appearance(_group(_mbid(22), "Summer Lights", recent, owner="Rio Park"), _mbid(32), [(RIO, "Rio Park")]),
    ]  # fmt: skip
    mb.relations = [{"type": "producer", "target_type": "recording", "id": _mbid(41), "title": "Produced Song",
                     "date": recent}]  # fmt: skip
    r = sam.post(f"{API}/collection-profiles", json={"name": "Featured only",
                                                     "settings": {"collaboration_roles": ["featured", "remixer"]}})  # fmt: skip
    assert r.status_code == 201, r.text
    profile_id = r.json()["id"]
    body = {"kind": "credit_role", "subject": {"musicbrainz_artist_id": ANA, "name": "Ana Vale"},
            "filters": {"roles": ["featured", "producer"]}}  # fmt: skip
    sams = _create(sam, {**body, "profile_id": profile_id})
    kims = _create(kim, body)  # no profile sets roles: everything the target watches
    sam_user, kim_user = _user(db, "sam"), _user(db, "kim")
    target_rows = {t.id: t for t in db.scalars(select(MonitoringTarget))}
    assert collaborations.proposed_roles(db, sam_user, target_rows[uuid.UUID(sams["id"])]) == {"featured"}
    assert collaborations.proposed_roles(db, kim_user, target_rows[uuid.UUID(kims["id"])]) == {
        "featured",
        "producer",
    }
    out = targets.check_reference(db, _ref(db, "credits"), Budget())
    db.commit()
    assert out["checked"] == 1, out
    assert mb.ops("artist_relations") == 1  # one shared reference, browsed for the roles its targets watch
    sam_items = collaborations.inbox_items(db, sam_user, since=None, limit=20)
    kim_items = collaborations.inbox_items(db, kim_user, since=None, limit=20)
    assert sorted(i.title for i in sam_items if i.kind == "collaboration") == ["Summer Lights"]
    assert sorted(i.title for i in kim_items if i.kind == "collaboration") == [
        "Produced Song",
        "Summer Lights",
    ]
    matched = list(db.scalars(select(CollectionHistory).where(CollectionHistory.action == "target_matched")))
    counts = {str(h.user_id): h.details["count"] for h in matched}
    assert counts == {str(sam_user.id): 1, str(kim_user.id): 2}
    # the target's own matches list still shows everything its roles found
    assert _match_titles(sam, sams["id"]) == ["Produced Song", "Summer Lights"]


# --- discovery searches -------------------------------------------------------------------------------------------


def test_searches_capped_and_interval_limited(
    people: dict[str, ApiClient], db: Session, mb: FakeMusicBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    sam, kim = people["sam"], people["kim"]
    recent = (clock.today_utc() - timedelta(days=2)).isoformat()
    mb.found_groups = [_group(_mbid(60 + i), f"Fresh {i}", recent, owner=f"Band {i}") for i in range(5)]
    mb.found_groups.append(_group(_mbid(70), "Classic", "2001-01-01", owner="Old Band"))
    r = sam.post(
        f"{API}/watch/targets", json={"kind": "search", "filters": {"genre": "shoegaze", "composer": "Bach"}}
    )
    assert r.status_code == 422 and "composer" in r.text
    _create(sam, {"kind": "search", "filters": {"date_from": "2026"}}, 422)  # nothing narrows it: no crawling
    _create(sam, {"kind": "search", "subject": {"q": "x"}, "filters": {"genre": "shoegaze"}}, 422)
    mine = _create(sam, {"kind": "search", "filters": {"genre": "Shoegaze", "primary_type": "album"}})
    theirs = _create(kim, {"kind": "search", "filters": {"primary_type": "album", "genre": "shoegaze"}})
    assert mine["reference"] == theirs["reference"] and mine["reference"]["provider"] == "musicbrainz"
    settings.put_group(db, "watch", {"search_results_per_run": 2})
    db.commit()
    ref = _ref(db, "search")
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["matched"] == 4 and mb.ops("search_release_groups") == 1, out  # two results each, one request
    query = next(c[1] for c in mb.calls if c[0] == "search_release_groups")
    assert 'tag:"shoegaze"' in query and 'primarytype:"album"' in query, query
    assert len(_match_titles(sam, mine["id"])) == 2 and _match_titles(kim, theirs["id"]) == _match_titles(
        sam, mine["id"]
    )
    # at most once per interval, however it's asked for
    ref = _ref(db, "search")
    checked = ref.checked_at
    assert (
        checked is not None
        and ref.next_refresh_at is not None
        and ref.next_refresh_at >= checked + timedelta(hours=24)
    )
    _due(db, ref)
    out = targets.check_reference(db, ref, Budget())
    assert out["deferred"] == 1 and mb.ops("search_release_groups") == 1, out
    assert ref.next_refresh_at == checked + timedelta(hours=24)
    db.commit()
    r = sam.post(f"{API}/watch/targets/{mine['id']}/refresh")
    assert r.status_code == 202 and "checked_at" in r.json() and "job" not in r.json(), r.text
    # a day later: the next results (the old one stays known, never offered)
    later = clock.now() + timedelta(hours=25)
    monkeypatch.setattr(clock, "now", lambda: later)
    ref = _ref(db, "search")
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["matched"] == 4 and mb.ops("search_release_groups") == 2, out
    assert len(_match_titles(sam, mine["id"])) == 4 and "Classic" not in _match_titles(sam, mine["id"])
    _create(kim, {"kind": "search", "filters": {"genre": "dream pop"}})
    settings.put_group(db, "watch", {"search_results_per_run": 2, "max_searches_per_user": 2})
    db.commit()
    r = kim.post(f"{API}/watch/targets", json={"kind": "search", "filters": {"tag": "1990s"}})
    assert r.status_code == 409 and "max_searches_per_user" in r.text


# --- announcement feeds and module targets: the network -----------------------------------------------------------


def _rss(recent: str) -> bytes:
    return f"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Night &lt;b&gt;Label&lt;/b&gt; news</title>
<item><guid>n1</guid><title>&lt;script&gt;alert(1)&lt;/script&gt;New single &lt;b&gt;out&lt;/b&gt;</title>
<description><![CDATA[<p onclick="x()">Our <a href="https://evil.example/x">new single</a> is out.</p><img src="https://track.example/p.gif"><script>steal()</script>]]></description>
<link>https://news.example.org/n1</link><pubDate>{recent}</pubDate></item>
<item><guid>n2</guid><title>Tour dates https://tour.example.org/2027</title><description>See you on tour. Tickets: www.tickets.example.org/t1</description><pubDate>{recent}</pubDate></item>
<item><guid>old</guid><title>Back in 2001</title><pubDate>Mon, 01 Jan 2001 00:00:00 +0000</pubDate></item>
<item><guid>ep1</guid><title>Podcast episode</title><enclosure url="https://news.example.org/ep1.mp3" type="audio/mpeg" length="1"/><pubDate>{recent}</pubDate></item>
</channel></rss>""".encode()


BOMB = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;"><!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;">]>
<rss version="2.0"><channel><title>&lol3;</title><item><title>&lol3;</title></item></channel></rss>"""
XXE = b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<rss version="2.0"><channel><title>&xxe;</title></channel></rss>"""


class Network:
    """Public feed hosts, a private one, a redirect into it, and a community module (labels-module), behind fake
    DNS."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.feed = _rss(format_datetime(clock.now() - timedelta(days=2)))
        self.etag = '"v1"'
        self.module_items: list[Any] = []
        self.module_calls: list[tuple[dict[str, str], dict[str, Any]]] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        address = {"news.example.org": "93.184.216.34", "redirect.example.org": "93.184.216.35",
                   "big.example.org": "93.184.216.36", "bomb.example.org": "93.184.216.37",
                   "xxe.example.org": "93.184.216.38", "labels-module": "172.18.0.9"}.get(host, "10.0.0.7")  # fmt: skip
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def hosts(self) -> set[str]:
        return {r.headers.get("host", "") for r in self.requests}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.headers.get("host", "")
        if host.startswith("labels-module"):
            return self.module(request)
        if host == "redirect.example.org":
            return httpx.Response(302, headers={"location": "http://intranet.example.org/feed"})
        if host == "big.example.org":
            return httpx.Response(200, content=b"<rss><channel>" + b"x" * 5000 + b"</channel></rss>")
        if host == "bomb.example.org":
            return httpx.Response(200, content=BOMB)
        if host == "xxe.example.org":
            return httpx.Response(200, content=XXE)
        if host != "news.example.org":
            return httpx.Response(
                200, content=self.feed
            )  # a private host would answer: it must never be asked
        if request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304)
        return httpx.Response(
            200, content=self.feed, headers={"etag": self.etag, "content-type": "application/rss+xml"}
        )

    def module(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/sonara/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0"})
        if path == "/sonara/v1/provider/watch_check":
            self.module_calls.append((dict(request.headers), body))
            return httpx.Response(200, json={"items": self.module_items, "cursor": "page-2"})
        return httpx.Response(200, json={})


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Network:
    from sonara.providers.catalog import registry

    fake = Network()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    registry.forget_modules()
    return fake


FEED_URL = "https://news.example.org/feed.xml"


def test_feeds_sanitized_ssrf_refused_and_conditional(
    people: dict[str, ApiClient], db: Session, net: Network, monkeypatch: pytest.MonkeyPatch
) -> None:
    sam, kim = people["sam"], people["kim"]
    # private, loopback and reserved addresses are refused, also behind a redirect; and malformed or huge answers
    monkeypatch.setattr(feeds, "MAX_BYTES", 2000)
    for url in ("https://intranet.example.org/feed", "http://127.0.0.1/feed", "http://[::1]/feed",
                "http://169.254.169.254/latest/meta-data", "https://user:secret@news.example.org/feed",
                "ftp://news.example.org/feed", "https://redirect.example.org/feed", "https://big.example.org/feed",
                "https://bomb.example.org/feed", "https://xxe.example.org/feed", "not a url"):  # fmt: skip
        r = sam.post(f"{API}/watch/targets", json={"kind": "feed", "subject": {"url": url}})
        assert r.status_code == 422, (url, r.text)
    assert not any(h.startswith(("intranet", "127.", "169.254", "[::1]")) for h in net.hosts())
    assert db.scalar(select(func.count()).select_from(ExternalCatalogReference)) == 0
    target = _create(sam, {"kind": "feed", "subject": {"url": "HTTPS://News.Example.org/feed.xml#top"}})
    assert target["name"] == "Night Label news" and target["url"] == FEED_URL
    fetched = len(net.requests)
    theirs = _create(kim, {"kind": "feed", "subject": {"url": FEED_URL}, "filters": {"keywords": ["TOUR"]}})
    assert (
        theirs["reference"] == target["reference"] and len(net.requests) == fetched
    )  # known feed: no second fetch
    ref = _ref(db, "feed")
    from sonara.services.watch import events as watch_events

    system: list[tuple[str, dict[str, Any]]] = []
    real_system = watch_events.emit_system
    monkeypatch.setattr(watch_events, "emit_system",
                        lambda d, name, payload, **kw: system.append((name, payload)) or real_system(d, name, payload, **kw))  # fmt: skip
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["checked"] == 1 and out["matched"] == 3, out  # sam: two items, kim: the one about the tour
    # a feed is its watchers' own: its items aren't server-wide catalog news (each owner gets discovery_matched)
    assert not [p for name, p in system if name == "watch.catalog_changed"], system
    events = {
        e.title: e
        for e in db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.source_kind == "feed"))
    }
    assert set(events) == {"New single out", "Tour dates", "Back in 2001"}  # the podcast episode isn't news
    single = events["New single out"]
    assert (
        single.change_type == "announcement"
        and single.confidence == "unconfirmed"
        and single.release_group_id is None
    )
    assert single.details["summary"] == "Our new single is out."
    for event in events.values():  # nothing in an item is kept as an address, run or followed
        assert "http" not in json.dumps(event.details) and "<" not in (event.title or "")
        assert "example.org" not in json.dumps(event.details) and "example.org" not in (event.title or "")
    assert (
        events["Tour dates"].details["summary"] == "See you on tour. Tickets:"
    )  # address-shaped text dropped
    assert events["Back in 2001"].details["offered"] is False  # the feed's back catalog: known, not news
    assert not any("evil.example" in h or "track.example" in h for h in net.hosts())
    assert _match_titles(sam, target["id"]) == ["New single out", "Tour dates"]
    assert _match_titles(kim, theirs["id"]) == ["Tour dates"]
    inbox = targets.inbox_items(db, _user(db, "sam"), since=None, limit=10)
    assert sorted(i.title for i in inbox) == ["New single out", "Tour dates"] and {i.kind for i in inbox} == {
        "announcement"
    }
    assert "Unconfirmed" in inbox[0].reasons[0].text
    # a conditional request: the stored ETag is sent, a 304 costs nothing more
    ref = _ref(db, "feed")
    assert ref.etag == '"v1"' and ref.content_hash
    _due(db, ref)
    assert targets.check_reference(db, ref, Budget())["matched"] == 0
    assert net.requests[-1].headers.get("if-none-match") == '"v1"'
    # a feed turned malicious: the check fails (recorded without addresses), nothing is stored
    net.feed, net.etag = BOMB, '"v2"'
    _due(db, ref)
    out = targets.check_reference(db, ref, Budget())
    assert out["failed"] == 1 and ref.last_error and "http" not in ref.last_error, out
    assert db.scalar(select(func.count()).select_from(CatalogChangeEvent)) == 3
    db.commit()
    # the feed's address is its owner's to see (the reference is shared, the view is theirs)
    assert sam.get(f"{API}/watch/targets/{target['id']}").json()["last_error"]


MODULE: dict[str, Any] = {
    "id": "community.example.labels", "name": "Label Scout", "version": "1.0.0", "sonara_api_version": "1",
    "runtime": "container", "entrypoint": "http://labels-module:8080", "capabilities": ["external_service"],
    "permissions": ["watch:targets"], "provider": {"name": "Label Scout", "capabilities": ["watch_targets", "label_releases"]},
    "watch_targets": [{"key": "bandcamp_label", "label": "Bandcamp label", "description": "A label's Bandcamp page",
                       "fields": {"label": {"type": "string", "title": "Label", "required": True}},
                       "min_interval_minutes": 720}],
}  # fmt: skip
MODULE_TYPE = "community.example.labels:bandcamp_label"


def test_module_target_type_end_to_end(people: dict[str, ApiClient], db: Session, net: Network) -> None:
    from sonara.providers.catalog import registry

    admin, sam, kim = people["admin"], people["sam"], people["kim"]
    assert admin.post(f"{API}/modules", json={"manifest": MODULE}).status_code == 201
    kinds = [k for k in sam.get(f"{API}/watch/target-kinds").json()["items"] if k["module_type"]]
    assert kinds == []  # not offered until the module is enabled with watch:targets granted
    r = admin.post(f"{API}/modules/{MODULE['id']}/permissions", json={"grant": ["watch:targets"], "deny": []})
    assert r.status_code == 200, r.text
    assert admin.post(f"{API}/modules/{MODULE['id']}/enable").status_code == 200
    registry.forget_modules()
    kinds = [k for k in sam.get(f"{API}/watch/target-kinds").json()["items"] if k["module_type"]]
    assert [(k["module_type"], k["label"], k["available"]) for k in kinds] == [
        (MODULE_TYPE, "Bandcamp label", True)
    ]
    assert "label" in kinds[0]["fields"]
    _create(sam, {"kind": "module", "module_type": MODULE_TYPE, "filters": {}}, 422)  # the required field
    _create(
        sam, {"kind": "module", "module_type": MODULE_TYPE, "filters": {"label": "Night", "other": 1}}, 422
    )
    _create(
        sam,
        {"kind": "module", "module_type": "community.example.labels:nope", "filters": {"label": "x"}},
        422,
    )
    _create(sam, {"kind": "module", "filters": {"label": "x"}}, 422)  # module_type goes with kind module
    mine = _create(sam, {"kind": "module", "module_type": MODULE_TYPE, "filters": {"label": "Night"}})
    theirs = _create(kim, {"kind": "module", "module_type": MODULE_TYPE, "filters": {"label": "Night"}})
    assert mine["reference"] == theirs["reference"] and mine["name"] == "Bandcamp label: Night"
    net.module_items = [
        {"kind": "announcement", "id": "a1", "title": "<script>alert(1)</script>New EP <b>soon</b>",
         "url": "https://labels.example/a1", "published_at": "2026-12-01"},
        {"kind": "recording", "id": "r1", "title": "Night Drive www.labels.example/r1", "isrc": "usabc2600001",
         "artist": "Ana Vale https://labels.example/ana", "confidence": 0.9},
        {"kind": "release", "id": "x1"},  # no title: dropped
        {"kind": "spam", "id": "s1", "title": "Not a kind"},  # not a kind: dropped
        "not even an object",
    ]  # fmt: skip
    ref = _ref(db, "module")
    out = targets.check_reference(db, ref, Budget())
    db.commit()
    assert out["checked"] == 1 and out["matched"] == 4, out  # two items for each of them
    assert len(net.module_calls) == 1  # one request for both people
    headers, body = net.module_calls[0]
    assert body == {"type": "bandcamp_label", "filters": {"label": "Night"}, "since": None, "cursor": None}
    assert "x-sonara-user" not in headers  # a module never learns who watches
    events = {
        e.title: e
        for e in db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.source_kind == "module"))
    }
    assert set(events) == {"New EP soon", "Night Drive"}
    assert {e.confidence for e in events.values()} == {"unconfirmed"}
    assert all("http" not in json.dumps(e.details) and "labels.example" not in json.dumps(e.details)
               for e in events.values())  # fmt: skip
    recording = db.get(ExternalRecording, events["Night Drive"].external_recording_id)
    assert recording is not None and recording.isrc == "USABC2600001"
    assert (
        _match_titles(sam, mine["id"]) == ["New EP soon", "Night Drive"] == _match_titles(kim, theirs["id"])
    )
    ref = _ref(db, "module")
    assert ref.details["cursor"] == "page-2" and ref.details["since"]
    assert ref.next_refresh_at is not None and ref.next_refresh_at >= clock.now() + timedelta(minutes=719)
    # the next check sends the module's cursor; items already seen aren't recorded twice
    _due(db, ref)
    assert targets.check_reference(db, ref, Budget())["matched"] == 0
    assert net.module_calls[-1][1]["cursor"] == "page-2" and net.module_calls[-1][1]["since"]
    # disabled: no longer offered, and its targets' checks fail without touching anything
    assert admin.post(f"{API}/modules/{MODULE['id']}/disable").status_code == 200
    registry.forget_modules()
    assert not [k for k in sam.get(f"{API}/watch/target-kinds").json()["items"] if k["module_type"]]
    ref = _ref(db, "module")
    _due(db, ref)
    assert targets.check_reference(db, ref, Budget())["failed"] == 1
    assert len(net.module_calls) == 2
