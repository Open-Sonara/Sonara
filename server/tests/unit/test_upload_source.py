"""The original behind an edit upload (nightcore, sped up…), from its video title and description."""

from __future__ import annotations

import pytest

from sonara.services.versions.upload_source import EditSource, from_upload

# Descriptions as nightcore channels write them (trimmed).
# ruff: noqa: RUF001
VENYX = "Thank you so much for watching ❤️\n\nStream ➥ https://avamax.lnk.to/SweetButPsychoID\n➖➖➖\n🔊 Informations:\n\nArtist ➥ Ava Max\n\nSong ➥ Sweet but Psycho\n\n🎨 Artwork made by Someone"
RUBY = "✔ Ava Max - Sweet But Psycho\n✔ Lyrics in video!\n✔ Discord: https://discord.gg/x\n──────\n✔ Support Ava Max:\n• Stream it: https://avamax.lnk.to/x"


@pytest.mark.parametrize(
    ("title", "description", "uploader", "expected"),
    [
        (
            "「Nightcore」 Sweet but Psycho - Ava Max ♡ (Lyrics)",
            VENYX,
            "Nightcore Venyx",
            EditSource("nightcore", "Sweet but Psycho", "Ava Max", "description"),
        ),
        (
            "Nightcore - Sweet But Psycho (Lyrics)",
            RUBY,
            "RubyChan's Nightcore",
            EditSource("nightcore", "Sweet But Psycho", "Ava Max", "description"),
        ),
        # No description: "Nightcore - Song - Artist" (the edit word takes the artist's place).
        (
            "Nightcore - Sweet But Psycho - Ava Max - (Lyrics)",
            None,
            "NIGHT TIME MAFIA",
            EditSource("nightcore", "Sweet But Psycho", "Ava Max", "order"),
        ),
        # A trailing "(sped up)" keeps the usual "Artist - Song".
        (
            "Ava Max - Sweet but Psycho (sped up)",
            "",
            "speedy",
            EditSource("sped_up", "Sweet but Psycho", "Ava Max", "order"),
        ),
        # The description settles which side is the artist.
        (
            "Nightcore - Ava Max - Sweet but Psycho",
            "Original: Ava Max - Sweet but Psycho",
            "x",
            EditSource("nightcore", "Sweet but Psycho", "Ava Max", "description"),
        ),
        (
            "Sweet but Psycho - Ava Max (slowed + reverb)",
            "Artist: Ava Max",
            "y",
            EditSource("slowed_reverb", "Sweet but Psycho", "Ava Max", "description"),
        ),
        # A song alone, nothing naming the artist.
        (
            "Nightcore - Monster",
            "Subscribe for more!",
            "Nightcore Land",
            EditSource("nightcore", "Monster", None, "title"),
        ),
        # A nightcore channel that leaves the word out of its titles.
        (
            "Sweet but Psycho - Ava Max",
            None,
            "Nightcore Venyx",
            EditSource("nightcore", "Sweet but Psycho", "Ava Max", "order"),
        ),
    ],
)
def test_original_from_the_upload(
    title: str, description: str | None, uploader: str, expected: EditSource
) -> None:
    assert from_upload(title, description, uploader) == expected


def test_not_an_edit() -> None:
    assert from_upload("Ava Max - Sweet but Psycho [Official Music Video]", VENYX, "Ava Max") is None
    assert from_upload("Live Forever (Remastered)", None, "Oasis") is None


def test_track_title_names_the_edit() -> None:
    assert (
        EditSource("nightcore", "Sweet but Psycho", "Ava Max", "description").track_title()
        == "Sweet but Psycho (Nightcore)"
    )
    assert EditSource("sped_up", "Song", None, "title").track_title() == "Song (Sped Up)"
    assert EditSource("nightcore", "Nightcore Medley", None, "title").track_title() == "Nightcore Medley"
