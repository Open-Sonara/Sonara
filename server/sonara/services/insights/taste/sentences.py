"""Every sentence the taste pages say, in one place, so a test can read them all.

They are about the music somebody plays. They never say what kind of person somebody is, how somebody feels or whether a taste
is good: a narrow one isn't worse than a wide one, and a skip isn't a dislike. ``{…}`` are numbers and names of music.
"""

from __future__ import annotations

from typing import Any

__all__ = ["NOTES", "NOT_MEASURED", "SENTENCES", "number", "say"]

SENTENCES: dict[str, str] = {
    # the profile
    "genre_diversity": "Your plays are spread as if you listened to {n} genres equally often.",
    "genre_diversity_one": "Almost all of your plays are of one genre: {name}.",
    "artist_diversity": "Your plays are spread as if you listened to {n} artists equally often.",
    "artist_diversity_one": "Almost all of your plays are of one artist: {name}.",
    "exploration": "{percent} % of the songs you played were new to you.",
    "consistency": "From one month to the next, {percent} % of your plays stay with the same genres.",
    "older_music": "{percent} % of your plays are of music that came out more than {years} years ago.",
    "repeats": "{percent} % of your plays are of songs you had already played in this time.",
    "energy": "{percent} % of your plays are of songs with {level} energy, more than any other level.",
    "tempo": "Half of your plays are of songs between {low} and {high} BPM.",
    "versions": "{percent} % of your plays are of covers, live recordings, remixes and other versions, most often: {name}.",
    "versions_none": "None of your plays are of covers, live recordings, remixes or other versions.",
    "not_enough": "Not enough data: {n} plays say something about this, and it takes {needed}.",
    "nothing_before": "Not enough data: nothing is known from before this time, so every song would count as new.",
    "not_enough_months": "Not enough data: it takes {needed} months with {plays} plays each.",
    # how it changes
    "artist_emerging": "You play {name} more: {now} % of your plays, {then} % before.",
    "artist_new": "{name} is new among your plays: {now} % of them.",
    "artist_declining": "You play {name} less: {now} % of your plays, {then} % before.",
    "share_up": "More {name}: {now} % of your plays, {then} % before.",
    "share_down": "Less {name}: {now} % of your plays, {then} % before.",
    "subgenre_new": "{name} is new among what you play: {plays} plays, the first on {day}.",
    "sound_up": "The songs you play are {what} on average: {now}, {then} before.",
    "discovery_up": "More of the songs you play are new to you: {now} %, {then} % before.",
    "discovery_down": "Fewer of the songs you play are new to you: {now} %, {then} % before.",
    "rediscovered": "{name} is back: {plays} plays after {months} months without one.",
    "lasting": "It was so in {months} of the last three months.",
    "recent": "That may be temporary: it takes two of the last three months with {plays} plays each to call it lasting.",
    # diversity
    "effective_artists": "As varied as {n} artists played equally often.",
    "effective_genres": "As varied as {n} genres played equally often.",
    "diversity_score": (
        "Two of your plays picked at random are of different artists in {artists} % of all cases, and of different "
        "genres in {genres} %."
    ),
    # versions
    "covers": "{percent} % of your listening time is of covers.",
    "most_played_version": "You play this version of {name} most.",
    "cover_over_original": "You play the version by {artist} more than the original: {cover} plays against {original}.",
    "nightcore_up": "The share of nightcore in your plays goes up.",
    "nightcore_down": "The share of nightcore in your plays goes down.",
    "nightcore_steady": "The share of nightcore in your plays stays about the same.",
    "nightcore_none": "There is no nightcore among your plays.",
    # links to Time Machine
    "tm_best_tracks": "What you played most in {period}",
    "tm_top_artists": "Songs by the artists you played most in {period}",
    "tm_stopped": "Songs you played a lot in {period} and then not for a long time",
    "tm_albums": "Albums you played a lot in {period} and then not for a long time",
    "tm_genres": "Genres you listened to often in {period} and rarely now",
    "tm_active_month": "What you played in {period}, your most active month",
}  # fmt: skip

# what the pages say about themselves (they may name what the numbers are not)
NOTES: dict[str, str] = {
    "taste": "This describes the music you play. It says nothing about you as a person.",
    "sound": "Estimated from the sound of the files. It describes the music, not how you feel or how you are.",
    "diversity": "Playing few artists or genres a lot isn't worse than playing many. The numbers only say how your plays are spread.",
    "score": "The score is optional, rests on at least {needed} plays and moves towards 50 when there are few.",
}  # fmt: skip

# asked for by many, and not answered: there is nothing to measure it with (§0: never fabricate)
NOT_MEASURED: dict[str, tuple[str, str]] = {
    "popularity": ("Well-known or little-known music", "Sonara has no reliable numbers on how popular music is."),
    "acousticness": ("Acoustic or electronic", "Sonara's analysis doesn't measure how acoustic a recording is."),
    "instrumentalness": ("With or without singing", "Sonara's analysis doesn't find voices. Recordings marked as "
                         "instrumental versions are on the page about versions."),
    "embeddings": ("Similar sound", "Sonara's analysis doesn't compare recordings by their sound as a whole."),
}  # fmt: skip


def number(value: float, digits: int = 1) -> str:
    """``12``, ``12.5``: without a useless zero."""
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def say(key: str, **values: Any) -> str:
    """A sentence with its numbers and names in it."""
    return SENTENCES[key].format(**{k: number(v) if isinstance(v, float) else v for k, v in values.items()})
