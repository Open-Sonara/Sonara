"""Precedence resolution of per-source track metadata."""

from __future__ import annotations

from sonara.services.metadata.sources import SourceValues, normalize_precedence, resolve


def sources() -> list[SourceValues]:
    return [
        SourceValues(
            "embedded",
            False,
            {
                "title": "Song (Remaster)",
                "artists": ["Band"],
                "album": "LP",
                "album_artists": ["Band"],
                "year": 2011,
                "genres": ["Rock"],
            },
        ),
        SourceValues(
            "musicbrainz",
            True,
            {
                "title": "Song",
                "artists": ["The Band"],
                "mb_artist_ids": ["x"],
                "album": "LP (Deluxe)",
                "year": 1973,
                "label": "Label",
            },
        ),
        SourceValues("filename", False, {"title": "03 song"}),
    ]


def test_default_precedence_prefers_verified_provider_data() -> None:
    out = resolve(sources())
    assert out.values["title"] == "Song"
    assert out.sources["title"] == "musicbrainz"
    assert out.categories["title"] == "authoritative"
    assert out.values["label"] == "Label"


def test_groups_come_from_one_source() -> None:
    out = resolve(sources(), ("embedded", "authoritative", "enrichment", "inferred"))
    # Album identity comes wholly from the tags; MusicBrainz's album artist is not mixed in.
    assert (out.values["album"], out.values["album_artists"]) == ("LP", ["Band"])
    assert out.values["artists"] == ["Band"]
    assert "mb_artist_ids" not in out.values
    # Fields the preferred source lacks fall through to the next one.
    assert out.values["label"] == "Label"
    assert out.sources["label"] == "musicbrainz"


def test_unverified_provider_data_ranks_below_tags() -> None:
    items = [SourceValues(s.source, False, s.values) for s in sources()]
    out = resolve(items)
    assert out.values["title"] == "Song (Remaster)"
    assert out.categories["year"] == "embedded"


def test_inferred_values_fill_gaps_only() -> None:
    out = resolve(
        [SourceValues("embedded", False, {"artists": ["A"]}), SourceValues("filename", False, {"title": "x"})]
    )
    assert out.values["title"] == "x"
    assert out.categories["title"] == "inferred"


def test_normalize_precedence() -> None:
    assert normalize_precedence(None) == ("authoritative", "embedded", "enrichment", "inferred")
    assert normalize_precedence(["inferred", "bogus", "inferred"]) == ("inferred", "authoritative", "embedded",
                                                                       "enrichment")  # fmt: skip
