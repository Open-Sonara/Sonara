"""The letters of pictures and PDF files (``insights/render/fonts.py``): which font draws what, what happens to letters no
font has, text that runs from right to left, measuring and wrapping, and the files an administrator puts into the folder."""

from __future__ import annotations

import logging
import os
import random
import unicodedata
from pathlib import Path

import pytest
from fontTools.ttLib import TTCollection, TTFont

from sonara.services.insights.render import fonts as f
from tests.insights_render_helpers import (
    ARABIC,
    CJK,
    DEVANAGARI,
    EMOJI,
    GREEK,
    HEBREW,
    HOSTILE,
    fonts_with,
    hostile,
    make_font,
)

FAMILY_OF_FOUR = "\U0001f469\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"


def drawn(shaped: f.Shaped) -> str:
    return "".join(run.text for run in shaped.runs)


# --- only the bundled fonts ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["Björk", "Sigur Rós", "Łąki Łan", "Dvořák", "Группа крови", "Ünal «Straße»", "Žďár, İstanbul"]
)
def test_accents_and_cyrillic_are_drawn_with_the_bundled_font(name: str) -> None:
    shaped = f.bundled().shape(name)
    assert drawn(shaped) == name
    assert not shaped.lost
    assert {run.face.family for run in shaped.runs} == {"Geist"}


@pytest.mark.parametrize("name", ["Ωμέγα", "東京事変", "مرحبا", "שלום", "हिन्दी", "ไทย"])
def test_a_script_without_a_font_becomes_one_plain_mark(name: str) -> None:
    shaped = f.bundled().shape(name)
    assert drawn(shaped) == f.MARK
    assert shaped.lost
    assert shaped.text == name  # an SVG still shows it


def test_the_readable_part_of_a_name_stays() -> None:
    assert drawn(f.bundled().shape("東京事変 (Tokyo Incidents)")) == f"{f.MARK} (Tokyo Incidents)"
    assert (
        drawn(f.bundled().shape("東京 事変 live")) == f"{f.MARK} live"
    )  # one mark for several words in a row


def test_emoji_are_left_out_and_counted() -> None:
    shaped = f.bundled().shape(f"Summer {FAMILY_OF_FOUR} mix \U0001f3b5")
    assert drawn(shaped) == "Summer mix"
    assert shaped.lost
    assert drawn(f.bundled().shape("\U0001f3b5")) == f.MARK  # nothing at all would look like a mistake


def test_wide_and_fancy_letters_are_written_plainly() -> None:
    shaped = f.bundled().shape("Ｖａｐｏｒ 𝓜𝓲𝔁")  # noqa: RUF001
    assert drawn(shaped) == "Vapor Mix"
    assert not shaped.lost


def test_an_accent_no_font_has_leaves_the_letter() -> None:
    shaped = f.bundled().shape("x\u0361y")
    assert "x" in drawn(shaped) and "y" in drawn(shaped)
    assert "\ufffd" not in drawn(shaped)


# --- more fonts ------------------------------------------------------------------------------------------------------------


def test_a_font_in_the_folder_draws_its_script(tmp_path: Path) -> None:
    fonts = fonts_with(
        make_font(tmp_path / "cjk.ttf", CJK, family="Cjk"),
        make_font(tmp_path / "greek.ttf", GREEK, family="Greek"),
    )
    shaped = fonts.shape("Björk 東京 Ωμέγα")
    assert not shaped.lost
    assert [(r.face.family, r.text) for r in shaped.runs] == [
        ("Geist", "Björk "),
        ("Cjk", "東京 "),
        ("Greek", "Ωμέγα"),
    ]
    ends = [r.x + r.width for r in shaped.runs]
    assert [r.x for r in shaped.runs[1:]] == pytest.approx(ends[:-1])
    assert shaped.width == pytest.approx(ends[-1])


def test_a_word_is_drawn_with_one_font_or_not_at_all(tmp_path: Path) -> None:
    half = fonts_with(make_font(tmp_path / "half.ttf", GREEK[:20], family="Half"))
    assert drawn(half.shape("ωμέγα one")) == f"{f.MARK} one"
    both = fonts_with(tmp_path / "half.ttf", make_font(tmp_path / "whole.ttf", GREEK, family="Whole"))
    assert {r.face.family for r in both.shape("Ωμέγα").runs} == {"Whole"}


def test_an_empty_letter_in_a_font_counts_as_missing(tmp_path: Path) -> None:
    """Color fonts list their letters but have no outlines for them."""
    fonts = fonts_with(make_font(tmp_path / "color.ttf", [], empty=EMOJI, family="Color"))
    assert fonts.shape("\U0001f3b5 x").lost
    real = fonts_with(make_font(tmp_path / "real.ttf", EMOJI, family="Real"))
    assert not real.shape("\U0001f3b5 x").lost


def test_the_nearest_weight_is_used(tmp_path: Path) -> None:
    fonts = fonts_with(
        make_font(tmp_path / "a.ttf", CJK, family="Thin", weight=400),
        make_font(tmp_path / "b.ttf", CJK, family="Thick", weight=700),
    )
    assert fonts.shape("東京", f.REGULAR).runs[0].face.family == "Thin"
    assert fonts.shape("東京", f.BOLD).runs[0].face.family == "Thick"


# --- right to left ------------------------------------------------------------------------------------------------------------


def test_arabic_letters_are_joined_and_put_in_order(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "arabic.ttf", ARABIC, family="Arabic"))
    shaped = fonts.shape("سلام")
    assert shaped.rtl and not shaped.lost
    # from left to right: meem alone, the sign for lam with alef (final), seen at its beginning
    assert [unicodedata.name(c) for c in drawn(shaped)] == [
        "ARABIC LETTER MEEM ISOLATED FORM", "ARABIC LIGATURE LAM WITH ALEF FINAL FORM", "ARABIC LETTER SEEN INITIAL FORM"]  # fmt: skip


def test_numbers_and_latin_words_keep_their_direction_in_a_hebrew_name(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "hebrew.ttf", HEBREW, family="Hebrew"))
    assert drawn(fonts.shape("אבג 123 live (דה)")) == "(הד) live 123 גבא"
    latin_first = fonts.shape("Album אבג 12")
    assert not latin_first.rtl
    assert drawn(latin_first) == "Album 12 גבא"


def test_scripts_that_need_a_shaping_library_are_not_drawn_wrongly(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "hindi.ttf", DEVANAGARI, family="Hindi")).plain()
    shaped = fonts.shape("हिन्दी")
    assert shaped.lost and drawn(shaped) == f.MARK


# --- cleaning ------------------------------------------------------------------------------------------------------------------


def test_clean_takes_out_what_no_name_needs() -> None:
    assert f.clean("a\x00b\x1b[31m\tc\r\nd") == "a b [31m c d"
    assert f.clean("\u202egnp.exe\u202c") == "gnp.exe"
    assert f.clean("  two   spaces  ") == "two spaces"
    assert f.clean("e\u0301") == "é"
    assert len(f.clean("e" + "\u0301" * 300)) <= 1 + f.MAX_MARKS
    assert f.clean("\ud800x\ufffe") == "x"
    assert len(f.clean("x" * 100_000)) == f.MAX_TEXT
    assert f.clean(12) == "12"
    assert f.clean(None) == "None"


# --- measuring ---------------------------------------------------------------------------------------------------------------------


def test_fit_and_wrap_keep_to_the_room() -> None:
    fonts, name = f.bundled(), "A very long title that goes on and on (Extended Night Version)"
    for width in (40, 97, 300, 5000):
        short = fonts.fit(name, 20, width)
        assert fonts.width(short, 20) <= width
        assert short == name or short.endswith("…")
        for lines in (1, 2, 3):
            found = fonts.wrap(name, 20, width, lines)
            assert 1 <= len(found) <= lines
            assert all(fonts.width(line, 20) <= width for line in found)
    assert fonts.wrap("one two three", 20, 5000, 3) == ["one two three"]
    assert fonts.wrap("one two three", 20, fonts.width("one two", 20) + 1, 3) == ["one two", "three"]
    assert fonts.wrap("", 20, 100, 2) == []
    assert fonts.fit("abc", 20, 1) == ""  # no room for anything


def test_a_word_wider_than_the_line_is_broken() -> None:
    fonts = f.bundled()
    found = fonts.wrap("Donaudampfschifffahrt", 20, 100, 5)
    assert "".join(found) == "Donaudampfschifffahrt"
    assert len(found) >= 2


def test_lines_may_end_between_japanese_letters(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK, wide=1000))
    assert fonts.wrap("東京事変中村", 20, 60, 5) == ["東京事", "変中村"]


def test_hostile_text_never_fails_and_never_shows_a_box(tmp_path: Path) -> None:
    rng = random.Random(43)
    sets = [f.bundled(), fonts_with(make_font(tmp_path / "a.ttf", [*CJK, *GREEK, *ARABIC, *HEBREW]))]
    for text in [*HOSTILE, *(hostile(rng) for _ in range(300))]:
        for fonts in sets:
            shaped = fonts.shape(text)
            assert all(run.face.has(c) for run in shaped.runs for c in run.text)
            assert shaped == fonts.shape(text)
            short = fonts.fit(text, 14, 200)
            assert fonts.width(short, 14) <= 200
            assert len(fonts.wrap(text, 14, 200, 3)) <= 3


# --- the folder -----------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    found = tmp_path / "data" / "fonts"
    found.mkdir(parents=True)
    monkeypatch.setattr(f, "fonts_dir", lambda: found)
    monkeypatch.setattr(f, "_current", None)
    monkeypatch.setattr(f, "_RESCAN_S", 0.0)
    return found


def test_fonts_put_into_the_folder_are_found_and_kept(folder: Path) -> None:
    assert f.font_set() is f.bundled()
    make_font(folder / "cjk.ttf", CJK)
    first = f.font_set()
    assert not first.shape("東京").lost
    assert f.font_set() is first  # nothing changed, nothing read again
    (folder / "cjk.ttf").unlink()
    assert f.font_set().shape("東京").lost


def test_the_folder_is_not_looked_at_for_every_picture(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f, "_RESCAN_S", 60.0)
    first = f.font_set()
    make_font(folder / "cjk.ttf", CJK)
    assert f.font_set() is first


def test_a_missing_folder_is_fine(folder: Path) -> None:
    folder.rmdir()
    assert f.font_set() is f.bundled()


def test_files_that_are_no_fonts_are_skipped_with_a_line_in_the_log(
    folder: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folder / "broken.ttf").write_bytes(b"\x00\x01\x00\x00" + os.urandom(500))
    (folder / "page.ttf").write_text("<html>")
    (folder / "empty.otf").write_bytes(b"")
    (folder / "readme.txt").write_text("not a font")
    (folder / ".hidden.ttf").write_bytes(b"x")
    (folder / "folder.ttf").mkdir()
    cut = make_font(folder / "cut.ttf", CJK)
    cut.write_bytes(cut.read_bytes()[:300])
    make_font(folder / "good.ttf", GREEK)
    with caplog.at_level(logging.WARNING, logger="sonara.insights.fonts"):
        fonts = f.font_set()
    assert not fonts.shape("Ωμέγα").lost
    assert len(fonts.faces) == len(f.bundled().faces) + 1
    said = [r.getMessage().split()[2] for r in caplog.records]  # "font file <name> can't be used: …"
    assert sorted(said) == ["broken.ttf", "cut.ttf", "page.ttf"]
    monkeypatch.setattr(f, "MAX_BYTES", 100)
    assert f.font_set() is f.bundled()  # too large


def test_a_link_out_of_the_folder_is_not_followed(folder: Path, tmp_path: Path) -> None:
    outside = make_font(tmp_path / "elsewhere" / "cjk.ttf", CJK)
    try:
        (folder / "link.ttf").symlink_to(outside)
    except OSError:
        pytest.skip("links need a permission on this system")
    assert f.font_set() is f.bundled()


def test_every_font_of_a_collection_is_used(folder: Path, tmp_path: Path) -> None:
    collection = TTCollection()
    for name, codes in (("one", CJK), ("two", GREEK)):
        collection.fonts.append(TTFont(str(make_font(tmp_path / f"{name}.ttf", codes, family=name))))
    collection.save(str(folder / "both.ttc"))
    fonts = f.font_set()
    assert not fonts.shape("東京 Ωμέγα").lost
    assert {face.index for face in fonts.faces if not face.trusted} == {0, 1}


def test_the_short_way_for_easy_names_gives_the_same_result(monkeypatch: pytest.MonkeyPatch) -> None:
    fonts = f.FontSet(f.bundled().faces, shaping=False)
    rng = random.Random(3)
    letters = (
        [chr(c) for c in (*range(0x20, 0x530), *range(0x2010, 0x2030), 0x20AC, 0x2122)]
        + [" "] * 200
        + list("abcdefgh") * 40
    )
    names = [
        "",
        " ",
        "a  b",
        " a ",
        "x" * 5000,
        "Björk | Ночь",
        "Café\u0301",
        *("".join(rng.choices(letters, k=rng.randrange(1, 14))) for _ in range(4000)),
        *("".join(rng.choices(sorted(fonts._easy[f.BOLD]), k=20)) for _ in range(1000)),
    ]
    short = [(f.clean(n), *(fonts._shape(f.clean(n), w) for w in (f.REGULAR, f.BOLD))) for n in names]
    easy = fonts._easy
    assert sum(easy[f.REGULAR].issuperset(text) for text, *_ in short) > 1000
    monkeypatch.setattr(f, "_EASY", f.re.compile("(?!)"))
    fonts._easy = dict.fromkeys(easy, frozenset())
    assert [(f.clean(n), *(fonts._shape(f.clean(n), w) for w in (f.REGULAR, f.BOLD))) for n in names] == short


def test_note_says_what_to_do() -> None:
    assert f.note(0) is None
    assert (
        f.note(1)
        == "1 name uses characters this server's fonts can't draw. An administrator can add a font for them."
    )
    assert (f.note(3) or "").startswith("3 names use characters")


def test_the_fonts_license_is_shipped() -> None:
    folder = Path(f.__file__).resolve().parents[3] / "assets" / "fonts"
    assert any("OFL" in p.name or "LICENSE" in p.name.upper() for p in folder.iterdir())
    assert (folder / "Geist-Regular.ttf").is_file()
