"""Sonara Blend's guests (Phase 42, builder BQ): what the two sides send and get. The answers for guests are spelled out
field by field: nothing reaches someone without an account that isn't listed here."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import Field, StrictBool, StrictInt

from sonara.schemas.blend import Body
from sonara.schemas.common import Schema, UTCDateTime

# --- for the people who run a Blend ---------------------------------------------------------------------------------


class GuestLinkCreate(Body):
    """``expires_in_hours``: the last moment to join and the end of the guests' access (default: 7 days, at most the
    server's limit). ``max_uses``: how many may join with it (none: as many as fit)."""

    expires_in_hours: int | None = Field(default=None, ge=1, le=365 * 24)
    max_uses: int | None = Field(default=None, ge=1, le=50)


class GuestLinkOut(Schema):
    id: uuid.UUID
    created_at: UTCDateTime
    expires_at: UTCDateTime
    max_uses: int | None
    uses: int


class GuestLinkCreated(Schema):
    """The only answer with the link itself: ``path`` on this server's website."""

    link: GuestLinkOut
    path: str


class GuestOut(Schema):
    """A guest for the people who run the Blend. An anonymous one has no name, no color, no time they joined, and nothing
    about what they did."""

    member_id: uuid.UUID
    name: str
    color: int | None
    anonymous: bool
    joined_at: UTCDateTime | None
    expires_at: UTCDateTime
    last_seen_on: date | None
    added_music: bool | None


class GuestLimits(Schema):
    max_guests: int
    max_days: int
    default_hours: int
    max_open_links: int


class GuestsOut(Schema):
    available: bool  # the server lets Blends take guests
    allow_guests: bool  # this Blend does
    can_create: bool
    limits: GuestLimits
    links: list[GuestLinkOut]
    guests: list[GuestOut]


# --- for guests -----------------------------------------------------------------------------------------------------

Token = Field(min_length=1, max_length=200)
Ref = Field(min_length=1, max_length=40)


class GuestInvitationIn(Body):
    token: str = Token


class GuestChoices(Body):
    """Every one has to be said: nothing is agreed to by leaving it out."""

    attribution: StrictBool
    compatibility: StrictBool
    anonymous: StrictBool


class GuestJoinIn(Body):
    token: str = Token
    name: str = Field(default="", max_length=200)
    agree: Literal[True]
    choices: GuestChoices
    consent_version: StrictInt


class GuestAsked(Schema):
    attribution: bool
    compatibility: bool


class GuestInvitationOut(Schema):
    """``ref`` is the same for every link to one Blend; ``asked``: what its host would like."""

    ref: str
    name: str
    cover: list[str]
    until: UTCDateTime
    full: bool
    votes: bool
    consent_version: int
    asked: GuestAsked


class GuestBlendOut(Schema):
    ref: str
    name: str
    cover: list[str]


class GuestChoicesOut(Schema):
    attribution: bool
    compatibility: bool
    anonymous: bool


class GuestArtistOut(Schema):
    name: str
    ref: str


class GuestAnswersOut(Schema):
    discovery: Literal["familiar", "new"] | None
    energy: Literal["calm", "energetic"] | None
    versions: Literal["original", "any"] | None
    explicit: Literal["any", "clean"] | None
    decades: list[int]
    languages: list[str]


class GuestMusicOut(Schema):
    """What the guest entered: ``list_tracks`` rows of a list, ``profile``: a taste document, ``ratings``: how many."""

    artists: list[GuestArtistOut]
    genres: list[str]
    answers: GuestAnswersOut
    list_tracks: int
    profile: bool
    ratings: int


class GuestMeOut(Schema):
    blend: GuestBlendOut
    name: str
    choices: GuestChoicesOut
    until: UTCDateTime
    can_vote: bool
    playlist_at: UTCDateTime | None
    music: GuestMusicOut


class GuestJoinedOut(Schema):
    """The only answer with the guest's token."""

    token: str
    me: GuestMeOut


class GuestUpdateIn(Body):
    """Any of them."""

    name: str | None = Field(default=None, max_length=200)
    attribution: StrictBool | None = None
    compatibility: StrictBool | None = None
    anonymous: StrictBool | None = None


class GuestArtistIn(Body):
    name: str = Field(min_length=1, max_length=200)
    ref: str | None = Field(default=None, max_length=40)


class GuestAnswersIn(Body):
    discovery: Literal["familiar", "new"] | None = None
    energy: Literal["calm", "energetic"] | None = None
    versions: Literal["original", "any"] | None = None
    explicit: Literal["any", "clean"] | None = None
    decades: list[StrictInt] = Field(default_factory=list, max_length=15)
    languages: list[str] = Field(default_factory=list, max_length=20)

    def values(self) -> dict[str, Any]:
        return self.model_dump()


class GuestMusicIn(Body):
    """Parts that aren't sent stay. ``clear``: forget the list, the taste profile or every rating."""

    artists: list[GuestArtistIn] | None = Field(default=None, max_length=50)
    genres: list[str] | None = Field(default=None, max_length=30)
    answers: GuestAnswersIn | None = None
    clear: list[Literal["list", "profile", "ratings"]] = Field(default_factory=list, max_length=3)


class GuestImportIn(Body):
    text: str = Field(min_length=1, max_length=250_000)


class GuestImportOut(Schema):
    kind: Literal["list", "profile"]
    tracks: int
    skipped: int
    me: GuestMeOut


class GuestGenreOut(Schema):
    slug: str
    name: str
    parent: str | None


class GuestOptionsOut(Schema):
    genres: list[GuestGenreOut]
    decades: list[int]
    languages: list[str]


class GuestTrackOut(Schema):
    """``for_you``: there because of what you entered."""

    ref: str
    title: str
    artists: list[GuestArtistOut]
    album: str | None
    cover: str | None
    duration_ms: int | None
    rating: int | None
    for_you: bool


class GuestTracksOut(Schema):
    items: list[GuestTrackOut]
    next: int | None


class GuestRatingIn(Body):
    ref: str = Ref
    rating: StrictInt | None = Field(ge=1, le=5)


class GuestVoteIn(Body):
    ref: str = Ref
    vote: Literal["approve", "reject"] | None


class GuestVoteOut(Schema):
    ref: str
    title: str
    artists: list[GuestArtistOut]
    cover: str | None
    version: bool
    vote: Literal["approve", "reject"] | None
    outcome: Literal["open", "in", "out", "undecided"]


class GuestVotesOut(Schema):
    can_vote: bool
    items: list[GuestVoteOut]
