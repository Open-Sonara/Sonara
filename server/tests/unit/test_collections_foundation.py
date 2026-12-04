"""Sonara Collections (Phase 35) foundation, without a database: identity and requirement keys, settings validation,
template kinds, provider fields and the module provider's catalog answers."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from sonara.services.collections import keys
from sonara.services.settings import CollectionSettings

MB = "8F3C1A2B-1111-4222-8333-944455556666"


def test_identity_key_prefers_the_strongest_identifier() -> None:
    ext, comp, edition, track = (uuid.uuid4() for _ in range(4))
    assert keys.identity_key(musicbrainz_recording_id=MB, isrc="US-ABC-12-34567") == f"mbrec:{MB.lower()}"
    assert keys.identity_key(isrc="usabc1234567", external_recording_id=ext) == "isrc:USABC1234567"
    assert keys.identity_key(isrc="not an isrc", external_recording_id=ext) == f"ext:{ext}"
    assert keys.identity_key(composition_id=comp, versions=["nightcore", "sped_up", "nightcore"]) == (
        f"comp:{comp}:v=nightcore+sped_up"
    )
    assert keys.identity_key(composition_id=comp) == f"comp:{comp}"
    assert keys.identity_key(edition_id=edition, disc_number=None, position=3) == f"pos:{edition}:1:3"
    assert keys.identity_key(track_id=track) == f"track:{track}"
    with pytest.raises(ValueError, match="an identity needs"):
        keys.identity_key()
    # the same recording gives the same key wherever it comes from
    assert keys.identity_key(musicbrainz_recording_id=uuid.UUID(MB)) == keys.identity_key(
        musicbrainz_recording_id=MB
    )


def test_requirement_keys_are_stable_per_collection() -> None:
    edition = uuid.uuid4()
    identity = keys.identity_key(musicbrainz_recording_id=MB)
    # a tracklist position keeps its key after its recording's identifier is learned
    assert (
        keys.requirement_key("edition_track", edition_id=edition, disc_number=2, position=7)
        == f"pos:{edition}:2:7"
    )
    assert keys.requirement_key("recording", identity=identity) == identity
    assert (
        keys.requirement_key("video", identity=identity, video_kind="official")
        == f"video:official:{identity}"
    )
    with pytest.raises(ValueError, match="video kind"):
        keys.requirement_key("video", identity=identity, video_kind="hologram")
    with pytest.raises(ValueError, match="needs an identity key"):
        keys.requirement_key("recording", identity="title:some song")
    with pytest.raises(ValueError, match="needs its position"):
        keys.requirement_key("edition_track", edition_id=edition)
    long = keys.identity_key(
        composition_id=uuid.uuid4(), versions=[f"type_{i:02d}_{'x' * 24}" for i in range(8)]
    )
    assert long.startswith("sha:") and len(long) <= keys.IDENTITY_MAX
    assert keys.is_verified_identity(identity) and not keys.is_verified_identity(f"pos:{edition}:1:1")


def test_collection_settings_defaults_and_limits() -> None:
    cfg = CollectionSettings()
    # everything that acts on its own is off by default
    assert (
        cfg.enabled
        and not cfg.monitoring_enabled
        and not cfg.auto_acquire_enabled
        and not cfg.enrollment_enabled
    )
    assert cfg.priority_weights.explicit_request == 50 and cfg.priority_weights.large_file == -10
    assert cfg.catalog_requests_per_day == 2000 and cfg.digest_frequency == "daily"
    with pytest.raises(ValidationError):
        CollectionSettings(max_auto_acquisitions_per_user_day=30, max_auto_acquisitions_per_day=20)
    with pytest.raises(ValidationError):
        CollectionSettings(max_auto_acquisitions_per_day=200, max_auto_acquisitions_per_week=100)
    with pytest.raises(ValidationError):
        CollectionSettings(min_match_confidence=0.2)
    with pytest.raises(ValidationError):
        CollectionSettings.model_validate({"priority_weights": {"favorite_artist": 500}})
    with pytest.raises(ValidationError):
        CollectionSettings.model_validate({"surprise": True})


def test_template_kinds_in_every_place() -> None:
    from sonara.services import templates
    from sonara.services.modules import registry

    for kind in ("collection_profile", "collection"):
        assert kind in templates.KINDS and templates.PERMISSIONS[kind] == "collections.use"
        assert kind in registry.TEMPLATE_KINDS
        # registry entries of these kinds aren't counted as "from a newer Sonara" here
        assert registry._newer({"type": "template", "kind": kind}) is False
        manifest = templates.TemplateManifest.model_validate({
            "id": "io.github.someone.collector", "kind": kind, "name": "Collector", "version": "1.0.0",
            "content": {}})  # fmt: skip
        assert manifest.kind == kind


def test_catalog_provider_fields_and_module_answers() -> None:
    from sonara.providers.catalog import module
    from sonara.providers.catalog.base import Capability, ExternalCollection, ExternalTrack, Provider

    for cap in ("artist_discography", "release_groups", "release_tracklists", "upcoming_releases"):
        assert Capability(cap).value == cap
    plain = Provider()
    for call in (lambda: plain.get_artist_discography("a"), lambda: plain.get_release_group("g"),
                 lambda: plain.get_release("r"), lambda: plain.get_upcoming_releases("a")):  # fmt: skip
        with pytest.raises(Exception, match="does not support"):
            call()
    track = module.parse_track("mod_x", {"id": "t1", "title": "Song", "disc_number": 2, "position": 4,
                                         "musicbrainz_recording_id": MB, "isrc": "usabc1234567"})  # fmt: skip
    assert track is not None and (track.disc_number, track.position) == (2, 4)
    assert track.musicbrainz_recording_id == MB.lower() and track.isrc == "USABC1234567"
    found = module.parse_collection("mod_x", "album", {
        "id": "r1", "name": "Album (Deluxe)", "release_date": "2021-05", "release_type": "album",
        "secondary_types": ["live", "Not A Word", 3], "status": "official", "country": "gb", "barcode": "0123",
        "release_group_id": "g1", "disc_count": 2, "edition_label": "Deluxe", "tracks": [{"id": "t", "title": "A"}],
        "editions": [{"id": "r2", "name": "Album", "editions": [{"id": "deep", "name": "x"}]}]})  # fmt: skip
    assert found is not None
    assert (found.release_date, found.release_type, found.secondary_types, found.status, found.country) == (
        "2021-05",
        "album",
        ["live"],
        "official",
        "GB",
    )
    assert [e.id for e in found.editions] == ["r2"] and found.editions[0].editions == []  # one level only
    bad = module.parse_collection("mod_x", "album", {"id": "r", "name": "n", "release_date": "May 2021",
                                                     "release_type": "symphony", "status": "leaked"})  # fmt: skip
    assert bad is not None and (bad.release_date, bad.release_type, bad.status) == (None, None, None)
    data = ExternalCollection(
        "p", "album", "1", "Name", tracks=[ExternalTrack("p", "t", "T", position=1)]
    ).to_json()
    assert data["tracks"][0]["position"] == 1 and data["editions"] == []
