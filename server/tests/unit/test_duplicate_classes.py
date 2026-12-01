"""Phase 33 (§48.8): duplicate classes, quality variants and masterings, without a database."""

from __future__ import annotations

import uuid

from sonara.services.library import duplicates as d

CATEGORIES = {"nightcore": ("edit", True), "sped_up": ("edit", True), "remastered": ("release", True),
              "live": ("performance", False), "cover": ("performance", False), "translation": ("other", False)}  # fmt: skip


def info(*, lossless: bool = False, bitrate: int = 320, rate: int = 44_100, depth: int = 0,
         loudness: float | None = None, spread: float | None = 6.0, peak: float | None = -1.0,
         versions: tuple[str, ...] = ()) -> d._Info:  # fmt: skip
    return d._Info(id=uuid.uuid4(), isrc=None, mbid=None, title_key="song", artist_key="band", versions=versions,
                   duration_s=200.0, size=1, lossless=lossless, bitrate=bitrate, sample_rate=rate, bit_depth=depth,
                   loudness=loudness, loudness_range=spread if loudness is not None else None,
                   peak=peak if loudness is not None else None)  # fmt: skip


def test_quality_variants_and_re_encodes() -> None:
    assert d.quality_differs(info(lossless=True, bitrate=900, depth=16), info(bitrate=320))
    assert d.quality_differs(info(bitrate=320), info(bitrate=128))
    assert d.quality_differs(info(lossless=True, depth=24, rate=96_000), info(lossless=True, depth=16))
    assert not d.quality_differs(
        info(bitrate=256), info(bitrate=240)
    )  # another codec at about the same bitrate
    pair = [info(lossless=True, depth=16), info(bitrate=192)]
    assert d.classify("identical", pair, {"fingerprint"}, CATEGORIES) == "quality_variant"
    assert d.classify("same_recording", [info(), info()], {"isrc"}, CATEGORIES) == "re_encode"
    assert d.classify("exact", [info(), info()], {"checksum"}, CATEGORIES) == "identical_files"
    assert d.classify("possible", [info(), info()], {"metadata"}, CATEGORIES) == "similar_metadata"


def test_masterings_are_measured_not_guessed() -> None:
    quiet, loud = info(loudness=-14.0), info(loudness=-8.0)
    assert d.mastering_difference(quiet, loud) == {"loudness_lu": 6.0, "range_lu": 0.0, "peak_db": 0.0}
    assert d.mastering_difference(info(loudness=-9.0), info(loudness=-9.2, peak=-1.9)) is None  # a re-encode
    assert (
        d.mastering_difference(info(loudness=-9.0, spread=9.0), info(loudness=-9.5, spread=5.0)) is not None
    )
    assert d.mastering_difference(quiet, info()) is None  # not analysed: no claim
    # Fingerprints that match but another mastering: related, out of the duplicates. Identical files and metadata-only
    # pairs stay what they were.
    found = {(quiet.id, loud.id): d._Pair(reasons={"fingerprint"}, similarity=0.99, identical=True)}
    same, other = d.split_mastering([quiet, loud], found)
    assert same == {} and other[(quiet.id, loud.id)].reasons == {"fingerprint", "mastering"}
    exact = {(quiet.id, loud.id): d._Pair(reasons={"checksum"}, similarity=1.0, identical=True, exact=True)}
    assert d.split_mastering([quiet, loud], exact) == (exact, {})
    loose = {(quiet.id, loud.id): d._Pair(reasons={"metadata"})}
    assert d.split_mastering([quiet, loud], loose) == (loose, {})
    assert d.classify("related", [quiet, loud], {"mastering", "fingerprint"}, CATEGORIES) == "mastering"


def test_related_recordings_by_what_differs() -> None:
    original = info()
    assert d.classify("related", [original, info(versions=("nightcore", "sped_up"))], {"other_version"},
                      CATEGORIES) == "modified_performance"  # fmt: skip
    assert d.classify("related", [original, info(versions=("live",))], {"other_version"}, CATEGORIES) \
        == "independent_performance"  # fmt: skip
    assert d.classify("related", [original, info(versions=("remastered",))], {"other_version"}, CATEGORIES) \
        == "mastering"  # fmt: skip
    assert d.classify("related", [original, info(versions=("translation",))], {"other_version"}, CATEGORIES) \
        == "other_version"  # fmt: skip
    assert d.classify("related", [original, info()], {"same_song"}, CATEGORIES) == "different_recording"
