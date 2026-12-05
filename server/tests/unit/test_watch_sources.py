"""Sonara Watch (Phase 37) sources and targets (WS) without a database: feed parsing (plain text, audio items
skipped, malicious XML refused), feed addresses, module watch items, discovery search filters and queries, each kind's
filters, what a target's filters accept, errors without addresses, and version checks with a composition seed."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.providers.catalog.base import ExternalTrack
from sonara.providers.catalog.module import parse_watch_item
from sonara.services.external_discovery import reverse
from sonara.services.watch import collaborations, compositions, feeds, labels, searches, targets
from sonara.services.watch.types import ReferenceKey

# --- feeds --------------------------------------------------------------------------------------------------------

RSS = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Label &lt;i&gt;news&lt;/i&gt;</title>
<item><guid>a</guid><title>&lt;script&gt;alert(1)&lt;/script&gt;New &lt;b&gt;album&lt;/b&gt;</title>
<description><![CDATA[<style>p{}</style><p>Out <a href="javascript:x()">now</a></p><iframe src="https://x.example"></iframe>]]></description>
<link>javascript:alert(1)</link><pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title>Episode 4</title><enclosure url="https://cdn.example/ep4.mp3" type="audio/mpeg" length="1"/></item>
<item><title>   </title><description></description></item>
<item><title>Short tour</title><link>https://label.example/tour</link><pubDate>not a date</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Artist blog</title>
<entry><id>urn:1</id><title type="html">&lt;em&gt;Pre-order&lt;/em&gt; open</title><updated>2026-11-30T08:00:00Z</updated>
<link rel="alternate" href="https://artist.example/p/1"/><summary>Signed copies</summary></entry>
<entry><id>urn:2</id><title>Live session</title><link rel="enclosure" type="audio/ogg" href="https://artist.example/s.ogg"/></entry>
</feed>"""


def test_feed_items_are_plain_text_and_audio_is_skipped() -> None:
    items = feeds.parse(RSS)
    assert [i.title for i in items] == ["New album", "Short tour"]
    first = items[0]
    assert (
        first.summary == "Out now"
        and first.link is None
        and first.published == "2026-12-01"
        and first.guid == "a"
    )
    assert items[1].published is None and items[1].link == "https://label.example/tour"
    assert items[1].guid == "https://label.example/tour"  # no guid: the link identifies it
    atom = feeds.parse(ATOM)
    assert [(i.title, i.summary, i.published, i.guid) for i in atom] == [("Pre-order open", "Signed copies", "2026-11-30",
                                                                         "urn:1")]  # fmt: skip


def test_feed_items_are_capped() -> None:
    many = (
        b"<rss><channel><title>T</title>"
        + b"".join(
            f"<item><guid>{n}</guid><title>{'x' * 900} {n}</title><description>{'y' * 5000}</description></item>".encode()
            for n in range(80)
        )
        + b"</channel></rss>"
    )
    items = feeds.parse(many, max_items=100)
    assert len(items) == feeds.MAX_ITEMS
    assert all(len(i.title) <= feeds.TITLE_MAX and len(i.summary or "") <= feeds.SUMMARY_MAX for i in items)


@pytest.mark.parametrize("content", [
    b"""<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;">]>
<rss><channel><title>&c;</title></channel></rss>""",
    b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel><title>&x;</title></channel></rss>""",
    b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY % p SYSTEM "http://169.254.169.254/">%p;]><rss/>""",
    b"<html><body>Not a feed</body></html>",
    b"<rss><channel><title>unclosed",
    b"",
    b"\x00\x01binary",
])  # fmt: skip
def test_malicious_or_broken_feeds_are_refused(content: bytes) -> None:
    with pytest.raises(ValueError, match=r"RSS|Atom|channel"):
        feeds.parse(content)


def test_feed_addresses() -> None:
    assert (
        feeds.validate_url(" HTTPS://News.Example.org:443/feed?x=1#frag ")
        == "https://news.example.org/feed?x=1"
    )
    assert feeds.validate_url("http://news.example.org:8080") == "http://news.example.org:8080/"
    for bad in ("ftp://news.example.org/feed", "https://user:pw@news.example.org/feed", "https:///feed", "",
                "https://" + "a" * 2001 + ".org", "http://127.0.0.1/feed", "http://10.1.2.3/feed", "http://[::1]/"):  # fmt: skip
        with pytest.raises(ValidationFailed):
            feeds.validate_url(bad)
    assert feeds.reference_id("https://a.example/") == feeds.reference_id("https://a.example/")
    assert feeds.clean_filters({}) == {}
    assert feeds.clean_filters({"keywords": ["Tour", "<b>vinyl</b>", "tour"]}) == {
        "keywords": ["Tour", "vinyl"]
    }
    for bad in ({"keywords": ["x"] * 11}, {"keywords": [""]}, {"keywords": "tour"}, {"colour": 1}):
        with pytest.raises(ValidationFailed):
            feeds.clean_filters(bad)


# --- module watch items -------------------------------------------------------------------------------------------


def test_module_watch_items_are_checked_field_by_field() -> None:
    item = parse_watch_item({
        "kind": "release", "id": "r-1", "title": "<img src=x onerror=alert(1)>Night <b>Drive</b>", "artist": "<i>Ana</i>",
        "release_date": "2026-12-04", "published_at": "2026-12-01T10:00:00Z", "isrc": "usabc2600001",
        "musicbrainz_release_group_id": "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA", "url": "https://bandcamp.example/a",
        "confidence": 0.7, "extra": "ignored"})  # fmt: skip
    assert item is not None
    assert (item["title"], item["artist"], item["release_date"], item["isrc"]) == ("Night Drive", "Ana", "2026-12-04",
                                                                                   "USABC2600001")  # fmt: skip
    assert (
        item["musicbrainz_release_group_id"] == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" and "extra" not in item
    )
    odd = parse_watch_item({"kind": "announcement", "id": "a", "title": "News", "release_date": "soon",
                            "published_at": "<script>", "isrc": "nope", "musicbrainz_artist_id": "123",
                            "url": "javascript:alert(1)", "confidence": 3, "artist": 5})  # fmt: skip
    assert odd is not None
    assert all(odd[k] is None for k in ("release_date", "published_at", "isrc", "musicbrainz_artist_id", "url",
                                        "confidence", "artist"))  # fmt: skip
    assert (
        parse_watch_item({"kind": "announcement", "id": "a", "title": "x", "url": "http://plain.example"})[
            "url"
        ]
        is None
    )  # type: ignore[index]
    assert (
        parse_watch_item({"kind": "announcement", "id": "a", "title": "x", "confidence": True})["confidence"]
        is None
    )  # type: ignore[index]
    for bad in ({"kind": "spam", "id": "a", "title": "x"}, {"kind": "release", "title": "x"},
                {"kind": "release", "id": "a"}, {"kind": "release", "id": "a", "title": "<script>x</script>"},
                "text", None, ["release"]):  # fmt: skip
        assert parse_watch_item(bad) is None


# --- discovery searches -------------------------------------------------------------------------------------------


def test_search_filters() -> None:
    assert searches.validate_filters({"genre": " Shoegaze ", "country": "de", "date_from": "2026"}) == {
        "country": "DE", "date_from": "2026", "genre": "shoegaze", "provider": "musicbrainz"}  # fmt: skip
    with pytest.raises(ValidationFailed) as exc:
        searches.validate_filters({"genre": "jazz", "composer": "Bach"})
    assert "composition" in str(exc.value.details["fields"]["filters.composer"])  # what to do instead
    cases: list[tuple[dict[str, Any], str]] = [
        ({"date_from": "2026"}, "filters"),  # nothing narrows it
        ({"genre": "jazz", "date_from": "2026", "date_to": "2025"}, "filters.date_to"),
        ({"genre": "jazz", "primary_type": "boxset"}, "filters.primary_type"),
        ({"genre": "jazz", "country": "Germany"}, "filters.country"),
        ({"genre": "jazz", "provider": "spotify"}, "filters.provider"),
        ({"genre": "jazz", "provider": "deezer"}, "filters.genre"),  # Deezer: label or version type only
        ({"provider": "deezer", "country": "DE", "label": "Warp"}, "filters.country"),
        ({"label": "Warp", "version_type": "cover"}, "filters.label"),
        ({"version_type": "karaoke"}, "filters.version_type"),
        ({"genre": "jazz", "q": "anything"}, "filters.q"),
    ]
    for filters, field in cases:
        with pytest.raises(ValidationFailed) as exc:
            searches.validate_filters(filters)
        assert field in exc.value.details["fields"], (filters, exc.value.details)
    a = searches.validate_filters({"tag": "1990s", "primary_type": "album"})
    b = searches.validate_filters({"primary_type": "album", "tag": "1990S", "provider": "musicbrainz"})
    assert searches.reference_id(a) == searches.reference_id(b)
    with pytest.raises(ValidationFailed):
        searches.prepare(None, None, {"q": "x"}, {"tag": "x"})  # type: ignore[arg-type]


def test_search_queries() -> None:
    entity, query = searches.musicbrainz_query(
        {"genre": "dream pop", "primary_type": "ep", "date_from": "2026"}
    )
    assert entity == "release-group"
    assert query == 'tag:"dream pop" AND primarytype:"ep" AND firstreleasedate:[2026 TO 9999]'
    label = "11111111-1111-4111-8111-111111111111"
    entity, query = searches.musicbrainz_query({"label": label, "country": "DE", "date_to": "2025-06"})
    assert (entity, query) == ("release", f"laid:{label} AND country:DE AND date:[0000 TO 2025-06]")
    entity, query = searches.musicbrainz_query({"label": 'Warp "Records"'})
    assert query == 'label:"Warp \\"Records\\""'
    entity, query = searches.musicbrainz_query({"version_type": "sped_up", "tag": "anime"})
    assert (entity, query) == ("recording", 'tag:"anime" AND recording:"sped up"')


# --- each kind's filters ------------------------------------------------------------------------------------------


def test_kind_filters() -> None:
    assert labels.clean_filters({"primary_types": ["single", "album", "single"], "date_from": "2026-01"}) == {
        "primary_types": ["album", "single"], "date_from": "2026-01"}  # fmt: skip
    for bad in ({"primary_types": ["boxset"]}, {"date_from": "January"}, {"genre": "x"}):
        with pytest.raises(ValidationFailed):
            labels.clean_filters(bad)
    assert (
        labels.mbid(" 11111111-1111-4111-8111-11111111111A ", "x") == "11111111-1111-4111-8111-11111111111a"
    )
    # roles are opt-in: at least one, from the list
    assert collaborations.clean_filters({"roles": ["producer", "featured"]}) == {
        "roles": ["featured", "producer"]
    }
    for bad in (
        {},
        {"roles": []},
        {"roles": ["uploader"]},
        {"roles": "featured"},
        {"roles": ["featured"], "x": 1},
    ):
        with pytest.raises(ValidationFailed):
            collaborations.clean_filters(bad)
    assert "uploader" not in collaborations.ROLES and "uploader" not in collaborations.LOCAL_ROLES
    assert "source_channel" not in collaborations.LOCAL_ROLES
    defaults = compositions.clean_filters({})
    assert defaults["types"] == [t for t in compositions.VERSION_TYPES if t in compositions.DEFAULT_TYPES]
    assert (defaults["min_confidence"], defaults["max_versions"], defaults["max_acquisitions"]) == (
        0.75,
        20,
        3,
    )
    for bad in ({"types": ["karaoke"]}, {"min_confidence": 0.2}, {"min_confidence": True}, {"max_versions": 0},
                {"max_versions": 101}, {"max_acquisitions": 11}, {"q": 1}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            compositions.clean_filters(bad)


def _row(kind: str, filters: dict[str, Any]) -> Any:
    from sonara.models import MonitoringTarget

    return MonitoringTarget(id=uuid.uuid4(), user_id=uuid.uuid4(), kind=kind, ref_provider="p", ref_kind="k",
                            ref_external_id="e", name="n", filters=filters, state="active")  # fmt: skip


def _match(title: str = "T", **facets: Any) -> targets.Match:
    return targets.Match(uuid.uuid4(), "change:x", "announcement", title, facets=facets)


def test_what_a_targets_filters_accept() -> None:
    comp = _row("composition", {"types": ["cover"], "min_confidence": 0.8})
    assert targets.accepts(comp, _match(version_type="cover", confidence=0.85))
    assert not targets.accepts(comp, _match(version_type="cover", confidence=0.79))
    assert not targets.accepts(comp, _match(version_type="remix", confidence=0.9))
    label = _row("label", {"primary_types": ["album"], "date_from": "2026"})
    assert targets.accepts(label, _match(primary_type="album", date="2026-03-01"))
    assert not targets.accepts(label, _match(primary_type="album", date="2025-12-31"))
    assert not targets.accepts(label, _match(primary_type="single", date="2026-03-01"))
    credits = _row("credit_role", {"roles": ["producer"]})
    assert targets.accepts(credits, _match(role="producer")) and not targets.accepts(
        credits, _match(role="featured")
    )
    feed = _row("feed", {"keywords": ["Vinyl"]})
    assert targets.accepts(feed, _match("New VINYL pressing")) and targets.accepts(
        feed, _match("x", summary="vinyl!")
    )
    assert not targets.accepts(feed, _match("Tour"))
    assert targets.accepts(_row("search", {}), _match())


def test_errors_never_carry_addresses() -> None:
    message = targets.safe_error("Couldn't fetch https://user:token@feeds.example/x?key=secret (HTTP 500)")
    assert "http" not in message and "secret" not in message and "HTTP 500" in message
    assert len(targets.safe_error("x" * 5000)) <= 500


def test_kinds_and_their_references() -> None:
    assert set(targets.REFERENCE_KINDS) == set(targets.KIND_MODULES)
    for kind in targets.KIND_MODULES:
        assert callable(targets.preparer(kind)) and callable(targets.executor(kind))
    with pytest.raises(ValueError, match="unknown target kind"):
        targets.preparer("planet")
    assert targets.budget_provider(_ref("feed", "feed")) == "feeds"
    assert targets.budget_provider(_ref("local", "work")) is None
    assert targets.budget_provider(_ref("musicbrainz", "label")) == "musicbrainz"
    draft = targets.TargetDraft(kind="label", name="L", reference=ReferenceKey("musicbrainz", "label", "x"))
    assert draft.reference_details == {} and draft.filters == {}


def _ref(provider: str, kind: str) -> Any:
    from sonara.models import ExternalCatalogReference

    return ExternalCatalogReference(provider=provider, kind=kind, external_id="x")


# --- versions of a composition (a seed without a library track) ---------------------------------------------------


def test_composition_seed_versions_are_validated() -> None:
    seed = reverse.Seed(
        None, "Paper Moon", "Ana Vale", isrc="USABC2600001", duration_ms=200_000, name="Paper Moon"
    )
    assert seed.song == "Paper Moon" and seed.original_isrc == "USABC2600001" and seed.original_ms == 200_000

    def check(title: str, artists: list[str], slug: str = "cover", word: str = "cover", **kw: Any) -> Any:
        return reverse.assess(ExternalTrack("p", "1", title, artists, **kw), seed, slug, word)

    found = check("Paper Moon (Cover)", ["Lou Rivers", "Ana Vale"])
    assert found is not None and found.confidence == 0.8 and "Paper Moon" in found.reasons[0]["text"]
    named = check("Paper Moon (Ana Vale cover)", ["Lou Rivers"])
    assert named is not None and named.confidence == 0.75
    assert check("Paper Moon (Cover)", ["Lou Rivers"]) is None  # possibly another song with this title
    assert check("Silver Sun (Cover)", ["Ana Vale"]) is None  # another song
    assert check("Paper Moon (Acoustic)", ["Ana Vale"]) is None  # not the type searched for
    assert check("Paper Moon (Cover)", ["Ana Vale"], isrc="usabc2600001") is None  # the original itself
    assert (
        check(
            "Paper Moon (Nightcore)", ["Kitsune", "Ana Vale"], "nightcore", "nightcore", duration_ms=400_000
        )
        is None
    )
    sped = check(
        "Paper Moon (Nightcore)", ["Kitsune", "Ana Vale"], "nightcore", "nightcore", duration_ms=165_000
    )
    assert sped is not None and sped.confidence > 0.8  # its length fits the speed change
