"""Phase 39 (Subsonic apps), pieces without a database: the serializer (JSON and XML say the same thing), the
envelope, JSONP callbacks, parameters, ids, the method registry, the mapping of Sonara errors to Subsonic codes and the
log redaction of credentials sent in URLs."""

from __future__ import annotations

import json
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from sonara import __version__
from sonara.core.errors import Conflict, Forbidden, NotFound, RateLimited, ValidationFailed
from sonara.core.logging import redact_text
from sonara.services.demo import DemoRestricted
from sonara.services.subsonic import envelope, errors, extensions, ids
from sonara.services.subsonic.errors import SubsonicError
from sonara.services.subsonic.params import Params
from tests.integration.subsonic_helpers import assert_xml_matches, find, find_all, q


def _both(payload: dict[str, Any]) -> tuple[dict[str, Any], ET.Element]:
    doc = envelope.document(payload)
    parsed = json.loads(envelope.to_json(doc))["subsonic-response"]
    root = ET.fromstring(envelope.to_xml(doc))  # noqa: S314 - our own output
    assert root.tag == q("subsonic-response")
    assert_xml_matches(parsed, root, "subsonic-response")
    return parsed, root


def test_envelope_and_payload_rules() -> None:
    when = datetime(2026, 12, 10, 18, 4, 5, 123456, tzinfo=UTC)
    some_id = uuid.uuid4()
    doc, root = _both({
        "album": {
            "id": some_id, "name": "Ünïcode & <tags>", "year": 2001, "starred": when, "userRating": None,
            "isCompilation": False, "replayGain": {}, "genres": [{"name": "Rock"}, {"name": "Jazz"}], "moods": [],
            "isrc": ["X1", "X2"], "song": [{"id": "1", "title": "A"}, {"id": "2", "title": "B", "bpm": 0}],
            "gain": 1.5, "nan": float("nan"), "skip": [None, {"id": "3"}],
        },
        "status": "overridden?",
    })  # fmt: skip
    assert {k: doc[k] for k in ("status", "version", "type", "serverVersion", "openSubsonic")} == {
        "status": "ok", "version": "1.16.1", "type": "sonara", "serverVersion": __version__, "openSubsonic": True}  # fmt: skip
    album = doc["album"]
    assert album["id"] == str(some_id) and album["starred"] == "2026-12-10T18:04:05.123Z"
    assert "userRating" not in album and "nan" not in album and album["skip"] == [{"id": "3"}]
    assert album["replayGain"] == {} and album["moods"] == [] and album["isrc"] == ["X1", "X2"]
    # XML: scalars are attributes, dicts children, lists repeated children, empty lists nothing, empty dicts empty
    xml_album = find(root, "album")
    assert xml_album is not None
    assert xml_album.get("isCompilation") == "false" and xml_album.get("name") == "Ünïcode & <tags>"
    replay_gain = find(xml_album, "replayGain")
    assert replay_gain is not None and len(replay_gain) == 0 and not replay_gain.attrib
    assert find(xml_album, "moods") is None
    assert [e.text for e in find_all(xml_album, "isrc")] == ["X1", "X2"]
    assert [e.get("title") for e in find_all(xml_album, "song")] == ["A", "B"]
    assert root.get("xmlns") is None  # parsed into the tag's namespace


def test_text_elements_carry_value_as_text() -> None:
    doc, root = _both({
        "lyricsList": {"structuredLyrics": [{"lang": "eng", "synced": True,
                                             "line": [{"start": 0, "value": "Hello"}, {"value": "World"}]}]},
        "lyrics": {"artist": "A", "title": "T", "value": "Plain words"},
        "genres": {"genre": [{"songCount": 2, "albumCount": 1, "value": "Rock"}]},
        "other": {"value": "an attribute here"},
    })  # fmt: skip
    lines = find_all(find_all(find(root, "lyricsList"), "structuredLyrics")[0], "line")  # type: ignore[arg-type]
    assert [(e.get("start"), e.text) for e in lines] == [("0", "Hello"), (None, "World")]
    lyrics = find(root, "lyrics")
    assert lyrics is not None and lyrics.text == "Plain words" and "value" not in lyrics.attrib
    genre = find_all(find(root, "genres"), "genre")[0]  # type: ignore[arg-type]
    assert genre.text == "Rock" and genre.get("songCount") == "2"
    other = find(root, "other")
    assert other is not None and other.get("value") == "an attribute here" and other.text is None
    assert doc["lyrics"]["value"] == "Plain words"


def test_xml_drops_characters_it_cannot_carry() -> None:
    doc = envelope.document({"song": {"title": "bad\x00\x07title￾", "comment": "tab\tok\U0001f600"}})
    root = ET.fromstring(envelope.to_xml(doc))  # noqa: S314
    song = find(root, "song")
    assert song is not None and song.get("title") == "badtitle" and song.get("comment") == "tab\tok\U0001f600"
    assert json.loads(envelope.to_json(doc))["subsonic-response"]["song"]["title"] == "bad\x00\x07title￾"


def test_errors_render_in_every_format() -> None:
    err = SubsonicError(errors.NOT_FOUND, "Song not found.", help_url="https://example.invalid/help")
    doc = envelope.document(error=err)
    assert doc["status"] == "failed" and doc["error"] == {"code": 70, "message": "Song not found.",
                                                          "helpUrl": "https://example.invalid/help"}  # fmt: skip
    root = ET.fromstring(envelope.to_xml(doc))  # noqa: S314
    error = find(root, "error")
    assert root.get("status") == "failed" and error is not None and error.get("code") == "70"
    limited = SubsonicError(0, "Too many.", headers={"Retry-After": "9"})
    response = envelope.render("jsonp", error=limited, callback="cb")
    assert response.status_code == 200 and response.headers["retry-after"] == "9"
    assert response.body.startswith(b'cb({"subsonic-response":{"status":"failed"') and response.body.endswith(
        b"});"
    )
    assert response.headers["content-type"].startswith("text/javascript")
    assert envelope.render("xml", {}).headers["content-type"] == "text/xml; charset=utf-8"
    assert envelope.render("json", {}).headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    ("fmt", "callback", "expected"),
    [
        (None, None, "xml"),
        ("XML", None, "xml"),
        ("json", None, "json"),
        (" Json ", None, "json"),
        ("yaml", None, "xml"),
        ("jsonp", "cb", "jsonp"),
        ("jsonp", "app.$cb_2", "jsonp"),
    ],
)
def test_formats(fmt: str | None, callback: str | None, expected: str) -> None:
    assert envelope.check_format(fmt, callback) == expected


@pytest.mark.parametrize(
    "callback", [None, "", "1cb", "cb()", "a-b", "a b", "x" * 65, "cb;alert(1)", "<script>"]
)
def test_jsonp_needs_a_plain_callback_name(callback: str | None) -> None:
    with pytest.raises(SubsonicError) as err:
        envelope.check_format("jsonp", callback)
    assert err.value.code == errors.MISSING_PARAMETER


def test_iso_times() -> None:
    assert envelope.iso(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05.000Z"  # naive: taken as UTC
    plus_two = datetime(2026, 1, 2, 5, 4, 5, 999999, tzinfo=timezone(timedelta(hours=2)))
    assert envelope.iso(plus_two) == "2026-01-02T03:04:05.999Z"


def test_params() -> None:
    p = Params([("id", "a"), ("id", "b"), ("id", ""), ("count", "500"), ("neg", "-3"), ("bad", "1.5"), ("flag", "TRUE"),
                ("empty", ""), ("f", "xml")], body=[("f", "json"), ("idx", "2"), ("idx", "0")])  # fmt: skip
    assert p.str("id") == "a" and p.list("id") == ["a", "b"] and p.str("missing", "d") == "d"
    assert p.str("f") == "json" and p.list("f") == ["json"]  # the body wins
    assert p.has("id") and not p.has("empty") and not p.has("missing") and "empty" in p.names()
    assert p.int("count", 10, min=0, max=100) == 100 and p.int("neg", min=0) == 0 and p.int("missing", 7) == 7
    assert p.int("empty", 7) == 7 and p.int_list("idx") == [2, 0]
    assert p.bool("flag") is True and p.bool("missing", True) is True
    assert p.required("id") == "a" and p.required_int("count") == 500
    for call, message in ((lambda: p.int("bad"), "Parameter bad must be a whole number."),
                          (lambda: p.bool("id"), "Parameter id must be true or false."),
                          (lambda: p.required("empty"), "Required parameter is missing: empty"),
                          (lambda: p.required_int("missing"), "Required parameter is missing: missing"),
                          (lambda: p.int_list("id"), "Parameter id must be a whole number.")):  # fmt: skip
        with pytest.raises(SubsonicError) as err:
            call()
        assert (err.value.code, err.value.message) == (10, message)


def test_ids() -> None:
    some = uuid.uuid4()
    assert ids.parse(str(some)) == some and ids.parse(f" {some} ") == some
    for bad in (None, "", "12", "al-" + str(some), "not a uuid"):
        with pytest.raises(SubsonicError) as err:
            ids.parse(bad, "Album")
        assert (err.value.code, err.value.message) == (70, "Album not found.")
    assert ids.parse_many([str(some), str(some)]) == [some, some]
    assert ids.album_art(some) == f"al-{some}" and ids.artist_art(some) == f"ar-{some}"
    assert ids.playlist_art(some) == f"pl-{some}"
    for prefix, kind in (("al", "album"), ("ar", "artist"), ("tr", "track"), ("pl", "playlist")):
        assert ids.parse_cover_art(f"{prefix}-{some}") == (kind, some)
    assert ids.parse_cover_art(str(some)) == (None, some)  # a bare id: an album, artist or track id
    for bad in ("xx-" + str(some), "al-", "al-nope", None):
        with pytest.raises(SubsonicError) as err:
            ids.parse_cover_art(bad)
        assert err.value.code == 70


def test_sonara_errors_map_to_subsonic_codes() -> None:
    cases = [(NotFound("Album not found."), 70), (Forbidden("No."), 50), (DemoRestricted("Not in the demo."), 50),
             (Conflict("Busy."), 0), (ValidationFailed({"name": ["too long"]}), 0), (RateLimited(30), 0)]  # fmt: skip
    for exc, code in cases:
        mapped = errors.from_sonara(exc)
        assert mapped.code == code and mapped.message == exc.message
    assert errors.from_sonara(RateLimited(30)).headers == {"Retry-After": "30"}
    assert errors.missing("id").body() == {"code": 10, "message": "Required parameter is missing: id"}
    assert errors.not_found("Song").body() == {"code": 70, "message": "Song not found."}


def test_registry() -> None:
    from sonara.api.subsonic import registry

    assert registry.lookup("ping") is not None and registry.lookup("PING") is registry.lookup("ping")
    assert registry.lookup("getopensubsonicextensions") is not None
    assert registry.lookup("getOpenSubsonicExtensions").public  # type: ignore[union-attr]
    assert not registry.lookup("ping").public  # type: ignore[union-attr]
    assert registry.lookup("nothing") is None
    with pytest.raises(ValueError, match="registered twice"):
        registry.method("Ping")(lambda ctx: {})
    with pytest.raises(ValueError, match="at least one name"):
        registry.method()


def test_extensions_list() -> None:
    advertised = extensions.advertised()
    assert [e["name"] for e in advertised] == ["apiKeyAuthentication", "formPost", "songLyrics", "transcodeOffset",
                                               "indexBasedQueue", "playbackReport", "topSongsByArtistId"]  # fmt: skip
    assert next(e for e in advertised if e["name"] == "songLyrics")["versions"] == [1, 2]
    assert extensions.required_methods()["indexBasedQueue"] == ("savePlayQueueByIndex", "getPlayQueueByIndex")


def test_credentials_in_urls_are_redacted_from_logs() -> None:
    line = "GET /rest/stream?u=me&p=enc:6869&t=26719a1196d2a940705a59634eb18eab&s=c19b2d&apiKey=sns_abc&id=1"
    redacted = redact_text(line)
    for secret in ("enc:6869", "26719a1196d2a940705a59634eb18eab", "c19b2d", "sns_abc"):
        assert secret not in redacted
    assert "id=1" in redacted and "u=me" in redacted


def test_info_text_fields_are_elements_in_xml() -> None:
    doc, root = _both({"artistInfo2": {"biography": "Bio <b>", "musicBrainzId": "", "largeImageUrl": "https://x/y?a=1&b=2",
                                       "similarArtist": [{"id": "ar1", "name": "Other"}]},
                       "albumInfo": {"notes": "Notes", "musicBrainzId": "mb"}})  # fmt: skip
    info = find(root, "artistInfo2")
    assert info is not None and info.attrib == {}
    assert [(e.tag.split("}")[1], e.text or "") for e in info] == [
        ("biography", "Bio <b>"),
        ("musicBrainzId", ""),
        ("largeImageUrl", "https://x/y?a=1&b=2"),
        ("similarArtist", ""),
    ]
    album = find(root, "albumInfo")
    assert album is not None and [e.text for e in album] == ["Notes", "mb"]
    assert doc["artistInfo2"]["biography"] == "Bio <b>"  # JSON: fields like any other


def test_legacy_clients_leave_out_contributors() -> None:
    assert envelope.is_legacy_client("DSub") and envelope.is_legacy_client(" dsub ")
    assert not envelope.is_legacy_client("Symfonium") and not envelope.is_legacy_client(None)
    payload = {"song": [{"id": "1", "contributors": [{"role": "composer", "artist": {"id": "a", "name": "C"}}],
                         "artists": [{"id": "a2", "name": "A"}]}]}  # fmt: skip
    legacy = envelope.document(payload, legacy=True)["song"][0]
    assert "contributors" not in legacy and legacy["artists"] == [{"id": "a2", "name": "A"}]
    assert "contributors" in envelope.document(payload)["song"][0]
