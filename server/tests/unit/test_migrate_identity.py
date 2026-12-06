"""Sonara Migration identity (Phase 38, builder MI) without a database: the metadata policy matrix, the matching
options a plan may carry, source names, checksums and how albums and artists of a source are keyed."""

from __future__ import annotations

from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.migrate import identity, metadata
from sonara.services.migrate.records import TrackRecord

MBID = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"


# --- metadata policies --------------------------------------------------------------------------------------------


def _current(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"title": "Old", "artists": ["Band"], "featured": [], "album": ("Night", "Band"),
                            "track_number": 3, "disc_number": None, "year": None, "isrc": None, "explicit": None,
                            "composer": None}  # fmt: skip
    return base | over


def _decide(monkeypatch: pytest.MonkeyPatch, values: dict[str, Any], policy: dict[str, Any], *,
            current: dict[str, Any] | None = None, locks: set[str] | None = None,
            migration_locks: set[str] | None = None, backed: bool = False,
            authoritative: set[str] | None = None) -> metadata.Decision:  # fmt: skip
    monkeypatch.setattr(metadata, "_current", lambda _track: current or _current())

    class _Plan:
        metadata_policy = policy

    return metadata.decide(
        None,  # type: ignore[arg-type]
        values,
        metadata.policy_of(_Plan()),
        locks=locks or set(),
        migration_locks=migration_locks or set(),
        backed=backed,
        authoritative=authoritative or set(),
    )


def test_preserve_changes_nothing_and_keeps_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "New", "year": 1999}, {"mode": "preserve"})
    assert out.applied() == {} and out.candidates == {"title": "New", "year": 1999}


def test_fill_missing_only_fills_empty_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "New", "year": 1999, "track_number": 3}, {"mode": "fill_missing"})
    assert out.fills == {"year": 1999} and out.sets == {} and out.candidates == {"title": "New"}
    # an "Unknown Artist" placeholder counts as missing
    out = _decide(monkeypatch, {"artists": ["Real Band"]}, {"mode": "fill_missing"},
                  current=_current(artists=["Unknown Artist"]))  # fmt: skip
    assert out.fills == {"artists": ["Real Band"]}


def test_prefer_source_sets_and_per_field_policies_win(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "New", "year": 1999},
                  {"mode": "prefer_source", "fields": {"title": "preserve"}})  # fmt: skip
    assert out.sets == {"year": 1999} and out.candidates == {"title": "New"}


def test_locks_win_unless_overridden_or_set_by_a_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "New"}, {"mode": "prefer_source"}, locks={"title"})
    assert out.locked == ["title"] and out.applied() == {}
    out = _decide(monkeypatch, {"title": "New"}, {"mode": "prefer_source", "override_locks": ["title"]},
                  locks={"title"})  # fmt: skip
    assert out.sets == {"title": "New"}
    out = _decide(monkeypatch, {"title": "New"}, {"mode": "prefer_source"}, locks={"title"},
                  migration_locks={"title"})  # fmt: skip
    assert out.sets == {"title": "New"}


def test_prefer_verified_needs_an_identifier_and_respects_authoritative_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {"title": "New", "year": 1999}
    unbacked = _decide(monkeypatch, values, {"mode": "prefer_verified"})
    assert (
        unbacked.sets == {} and unbacked.fills == {"year": 1999} and unbacked.candidates == {"title": "New"}
    )
    backed = _decide(monkeypatch, values, {"mode": "prefer_verified"}, backed=True, authoritative={"title"})
    assert backed.sets == {"year": 1999} and backed.candidates == {"title": "New"}


def test_merge_compatible_adds_featured_artists_but_never_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"artists": ["Band", "Guest"]}, {"mode": "merge_compatible"})
    assert out.sets == {"artists": ["Band", "Guest"]}
    out = _decide(monkeypatch, {"artists": ["Other"]}, {"mode": "merge_compatible"})
    assert out.applied() == {} and out.candidates == {"artists": ["Other"]}


def test_ask_turns_differences_into_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "New", "year": 1999, "album": ("Day", None)}, {"mode": "ask"})
    assert out.fills == {"year": 1999}
    assert out.conflicts["title"] == {"current": "Old", "source": "New"}
    assert out.conflicts["album"] == {"current": {"title": "Night", "album_artist": "Band"},
                                      "source": {"title": "Day", "album_artist": None}}  # fmt: skip


def test_equal_values_are_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _decide(monkeypatch, {"title": "  old ", "album": ("NIGHT", None)}, {"mode": "prefer_source"})
    assert out.applied() == {} and out.candidates == {} and out.conflicts == {}


def test_genres_join_unless_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _decide(monkeypatch, {"genres": ["Synthpop"]}, {"mode": "fill_missing"}).genres == ["Synthpop"]
    kept = _decide(monkeypatch, {"genres": ["Synthpop"]}, {"mode": "preserve"})
    assert kept.genres == [] and kept.candidates == {"genres": ["Synthpop"]}


def test_unknown_policies_fall_back_to_preserve() -> None:
    class _Plan:
        metadata_policy = {
            "mode": "overwrite_everything",
            "fields": {"title": "nonsense", "year": "fill_missing"},
        }

    policy = metadata.policy_of(_Plan())
    assert (
        policy.mode == "preserve" and policy.of("title") == "preserve" and policy.of("year") == "fill_missing"
    )


def test_source_values_drop_what_a_field_cannot_take() -> None:
    record = TrackRecord(source_id="1", title="  Song   Title ", artists=["A", "A", " "], album="Night",
                         track_number=0, disc_number=2, year=99999, isrc="us-abc-12-34567", explicit=True,
                         genres=["Pop", "Pop"], extra={"composer": "Someone"})  # fmt: skip
    values = metadata.source_values(record)
    assert values == {"title": "Song Title", "artists": ["A"], "album": ("Night", None), "disc_number": 2,
                      "isrc": "USABC1234567", "explicit": True, "composer": "Someone", "genres": ["Pop"]}  # fmt: skip


def test_source_names_fit_the_column() -> None:
    assert metadata.source_name("plex") == "mig:plex"
    long = metadata.source_name("community.module." + "x" * 40)
    assert len(long) <= 32 and long.startswith("mig:")
    assert long != metadata.source_name("community.module." + "y" * 40)


# --- matching options ---------------------------------------------------------------------------------------------


def test_matching_options_are_validated() -> None:
    assert identity.validate_matching(None) == {}
    clean = identity.validate_matching({"auto_threshold": 92, "review_threshold": 70,
                                        "methods": {"fingerprint": False}, "review_unmatched": True})  # fmt: skip
    assert clean == {"auto_threshold": 92, "review_threshold": 70, "methods": {"fingerprint": False},
                     "review_unmatched": True}  # fmt: skip
    for bad in ({"auto_threshold": 101}, {"auto_threshold": True}, {"auto_threshold": 80, "review_threshold": 90},
                {"methods": {"telepathy": True}}, {"methods": []}, {"review_candidates": "yes"}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            identity.validate_matching(bad)


def test_checksums_are_sha256_only() -> None:
    digest = "ab" * 32
    assert identity._checksum(f"SHA256:{digest}") == bytes.fromhex(digest)
    assert identity._checksum(f"md5:{digest}") is None
    assert identity._checksum("sha256:zz") is None
    assert identity._checksum(None) is None


# --- albums and artists -------------------------------------------------------------------------------------------


def test_various_artists_and_featured_artists_are_keyed_apart() -> None:
    assert identity.is_various("Various Artists") and identity.is_various("V.A.") is False
    assert identity.is_various("VA") and not identity.is_various("Vast")
    record = TrackRecord(source_id="1", title="T", artists=["Various Artists", "Main", "Guest", "Main"])
    assert [k for k, _, _ in identity.artist_keys(record)] == ["name:main", "name:guest"]
    with_ids = TrackRecord(source_id="1", title="T", artists=["Main", "Guest"],
                           musicbrainz_artist_ids=[MBID, ""], extra={"artist_ids": ["a1", None]})  # fmt: skip
    keys = identity.artist_keys(with_ids)
    assert keys[0] == ("id:a1", "Main", MBID) and keys[1] == ("name:guest", "Guest", None)


def test_album_keys_prefer_the_source_id_then_the_release() -> None:
    by_id = TrackRecord(source_id="1", album="Night", extra={"album_id": "42"})
    assert identity.album_key(by_id) == "id:42"
    by_release = TrackRecord(source_id="1", album="Night", musicbrainz_release_id=MBID)
    assert identity.album_key(by_release) == f"mbrel:{MBID}"
    by_name = TrackRecord(source_id="1", album="Night", artists=["Band"])
    assert (identity.album_key(by_name) or "").startswith("name:")
    assert identity.album_key(TrackRecord(source_id="1")) is None
