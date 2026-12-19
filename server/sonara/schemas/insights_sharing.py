"""Sonara Insights: cards, shares, links, the public profile, embeds and achievements in the API (Phase 43, builder IF).

What people without an account get is only what these models name (``Shared*``, ``CardPicture``, ``CardContentOut``,
``ChartOut``): texts and numbers. Nothing here has a field for an id, a device, an address or a file, and ``test_insights_links.py``
looks for one in every answer."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime, Written
from sonara.schemas.insights_dashboards import PortableProblem, PortableUnmatched
from sonara.schemas.insights_reports import ReportPerson, RunSection, RunWidget
from sonara.services.insights.card_content import CardAsk
from sonara.services.insights.profile import ProfileConfig

Design = str | dict[str, Any] | None


class _In(Written):
    model_config = ConfigDict(extra="forbid")


# --- what a card and a chart say (``render.cards.CardContent``, ``render.spec.ChartSpec``) -------------------------------------


class ChartSeriesOut(Schema):
    label: str
    values: list[float | None]
    unit: str | None
    unknown: str | None


class ChartOut(Schema):
    """A chart as texts and numbers. ``labels``: one name for each value of every series. ``null``: not known, never 0.
    ``previous``: the first series in the period before (``compared``). ``estimated``: true, or the places of the values that
    are. ``unknown``: what to say where there is no value."""

    kind: Literal["stat", "list", "line", "area", "bars", "stacked", "donut", "heatmap", "calendar", "histogram",
                  "progress", "table"]  # fmt: skip
    title: str
    subtitle: str
    unit: str
    labels: list[str]
    series: list[ChartSeriesOut]
    ranks: list[int | None]
    details: list[str]
    pictures: list[str | None]
    moves: list[int | Literal["new"] | None]
    previous: list[float | None]
    compared: str
    trend: list[float | None]
    ordered: bool
    estimated: bool | list[int]
    target: float | None
    target_label: str
    whole: float | None
    unknown: str
    percentages: bool
    week_start: int
    header: str
    notes: list[str]


class CardFactOut(Schema):
    value: str
    label: str


class CardEntryOut(Schema):
    """``picture``: a name in the card's ``pictures``. ``part``: 0 to 1, for a bar."""

    title: str
    detail: str
    value: str
    picture: str | None
    part: float | None


class CardContentOut(Schema):
    kind: str
    heading: str
    period: str
    name: str
    lead: CardEntryOut | None
    number: CardFactOut | None
    entries: list[CardEntryOut]
    facts: list[CardFactOut]
    chart: ChartOut | None
    backdrop: str | None
    notes: list[str]


class CardColorsOut(Schema):
    background: list[str]
    angle: int
    text: str
    accent: str


class CardDesignOut(Schema):
    format: Literal["story", "square", "wide"]
    layout: Literal["stack", "poster"]
    align: Literal["left", "center"]
    artwork: Literal["none", "tile", "backdrop"]
    colors: CardColorsOut
    show_period: bool
    show_name: bool
    show_mark: bool


# --- cards ------------------------------------------------------------------------------------------------------------------


class CardKindOut(Schema):
    """``about``: what ``subject_id`` names (an achievement, a Blend), else null. ``outside``: it can be shared and linked.
    ``ranking``: it has ``limit``; ``unit`` is also what a favorite goes by."""

    key: str
    label: str
    description: str
    about: Literal["achievement", "blend"] | None
    outside: bool
    ranking: bool


class CardDesignSummary(Schema):
    """``ref``: what to send as ``design``: the key of one Sonara comes with, or the id of one's own."""

    ref: str
    name: str
    description: str
    own: bool
    is_default: bool
    design: CardDesignOut


class CardDesignList(Schema):
    items: list[CardDesignSummary]


class CardDesignIn(_In):
    """``design``: the look itself; or ``file``: a file that was exported. One of the two."""

    name: str | None = Field(default=None, max_length=100)
    design: dict[str, Any] | None = None
    file: dict[str, Any] | None = None


class CardDesignUpdate(_In):
    name: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    design: dict[str, Any] | None = None


class CardDesignDefault(_In):
    design_id: uuid.UUID | None = None


class CardDesignFile(Schema):
    """A design as a file, for another person or server."""

    format: str
    version: int
    name: str
    description: str
    design: CardDesignOut


class CardOptions(Schema):
    kinds: list[CardKindOut]
    designs: list[CardDesignSummary]


class CardBasis(Schema):
    """What a card's numbers rest on. ``coverage``: the part of the plays that says what the card is about (a genre, an
    hour), null when all do or it doesn't matter. ``unknown_length``: plays whose length isn't known."""

    plays: int | None = None
    listened_ms: int | None = None
    imported_plays: int | None = None
    unknown_length: int | None = None
    coverage: float | None = None
    estimated: bool = False


class CardAskIn(_In):
    """``design``: ``ref`` of a design, the look itself, or null for the usual one."""

    card: CardAsk
    design: Design = None


class CardPreview(Schema):
    """``content`` null: ``message`` says why there is no card. ``pictures``: covers as data by the names in the content.
    ``design``: the look with colors that can be read, ``changed`` names what was moved for that. ``hidden``: what is in none
    of these numbers. ``notes``: what to tell about its PNG (names no font here can draw)."""

    content: CardContentOut | None
    pictures: dict[str, str]
    design: CardDesignOut
    changed: list[str]
    reason: str | None
    message: str | None
    first_day: date | None
    last_day: date | None
    basis: CardBasis
    hidden: list[str]
    notes: list[str]


class CardKeep(CardAskIn):
    title: str | None = Field(default=None, max_length=200)


class KeptCard(Schema):
    """A card as it was when it was made. ``origin``: ``user`` or ``flow`` (a workflow made it)."""

    id: uuid.UUID
    kind: str
    title: str
    created_at: UTCDateTime
    origin: Literal["user", "flow"]
    first_day: date | None
    last_day: date | None
    ask: CardAsk
    content: CardContentOut
    basis: CardBasis
    design: CardDesignOut


class KeptCardOut(KeptCard):
    """``pictures`` and ``notes``: see ``CardPreview``."""

    pictures: dict[str, str]
    notes: list[str]


class KeptCardList(Schema):
    items: list[KeptCard]
    next_cursor: str | None


# --- shares in the server -----------------------------------------------------------------------------------------------------


class ShareAsk(_In):
    """What to share. ``report`` and ``dashboard``: ``run_id`` (a report that was made) or ``dashboard_id`` (as it is now);
    ``setup``: ``dashboard_id`` or ``report_id``, to use with one's own listening; ``card``: ``card`` and ``design``."""

    kind: Literal["report", "dashboard", "setup", "card"]
    run_id: uuid.UUID | None = None
    dashboard_id: uuid.UUID | None = None
    report_id: uuid.UUID | None = None
    card: CardAsk | None = None
    design: Design = None
    title: str = Field(default="", max_length=200)


class ShareIn(ShareAsk):
    """``user_ids`` or ``role``. ``digest``: of the preview; 409 ``changed`` when it would show something else now."""

    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    role: str | None = Field(default=None, max_length=40)
    expires_at: UTCDateTime | None = None
    digest: str | None = Field(default=None, max_length=64)


class SharingLeftOut(Schema):
    """A widget that isn't part of it, and why."""

    widget: str
    title: str
    code: str
    message: str


class SharedPage(Schema):
    """A report or a dashboard as its reader sees it. ``widgets`` are drawn like a report's."""

    sections: list[RunSection]
    widgets: list[RunWidget]
    as_of: str
    first: date | None
    last: date | None


class SharedSetup(Schema):
    """``file``: the portable form (``GET …/file``); ``POST /insights/shared-with-me/{id}/use`` makes it one's own."""

    kind: Literal["dashboard", "report"]
    name: str
    description: str
    file: dict[str, Any]


class CardPicture(Schema):
    """A card to draw: see ``CardPreview``. ``name``: whose it is, when they show it."""

    content: CardContentOut | None
    pictures: dict[str, str]
    design: CardDesignOut
    name: str | None


class ShareContent(Schema):
    """One of the three, after ``kind``."""

    page: SharedPage | None = None
    setup: SharedSetup | None = None
    card: CardPicture | None = None


class SharePreview(Schema):
    """Exactly what is stored. ``permissions``: what readers need. ``problems``: why it can't be shared; ``hidden``: what is in
    none of these numbers."""

    kind: str
    title: str
    content: ShareContent
    digest: str
    permissions: list[str]
    left_out: list[SharingLeftOut]
    problems: list[str]
    hidden: list[str]


class ShareOut(Schema):
    """``state``: ``active``; ``outdated``: you hide something now that you didn't then, so nobody sees it: share it again;
    ``off``: you turned Insights off."""

    id: uuid.UUID
    kind: Literal["report", "dashboard", "setup", "card"]
    title: str
    state: Literal["active", "outdated", "expired", "revoked", "off"]
    role: str | None
    people: list[ReportPerson]
    permissions: list[str]
    created_at: UTCDateTime
    expires_at: UTCDateTime | None
    revoked_at: UTCDateTime | None


class ShareRole(Schema):
    code: str
    name: str


class ShareList(Schema):
    """``roles``: who can be chosen besides people (``GET /people``)."""

    items: list[ShareOut]
    roles: list[ShareRole]
    next_cursor: str | None


class SharedWithMe(Schema):
    id: uuid.UUID
    kind: Literal["report", "dashboard", "setup", "card"]
    title: str
    owner: ReportPerson
    created_at: UTCDateTime
    expires_at: UTCDateTime | None


class SharedWithMeList(Schema):
    items: list[SharedWithMe]
    next_cursor: str | None


class SharedWithMeOut(SharedWithMe):
    content: ShareContent


class SetupUse(_In):
    """``preview``: only say what would be different here."""

    name: str | None = Field(default=None, max_length=120)
    preview: bool = False


class SetupUsed(Schema):
    """``id``: the new dashboard or report (null with ``preview``). ``unmatched``: things in its filters that aren't in this
    library; ``problems``: widgets that can't show anything here."""

    kind: Literal["dashboard", "report"]
    id: uuid.UUID | None
    name: str
    widgets: int
    unmatched: list[PortableUnmatched]
    problems: list[PortableProblem]


# --- the public profile -------------------------------------------------------------------------------------------------------------


class ProfileStatistic(Schema):
    key: str
    label: str
    description: str


class InsightsProfileOut(Schema):
    """``statistics``: what there is to turn on, in the order of the page. ``available`` false: nobody sees it now, ``reason``
    says why. ``left_out``: what is in none of these numbers."""

    visibility: Literal["private", "unlisted", "public"]
    config: ProfileConfig
    statistics: list[ProfileStatistic]
    handle: str | None
    available: bool
    reason: str | None
    left_out: list[str]


class InsightsProfileIn(_In):
    visibility: Literal["private", "unlisted", "public"]
    config: ProfileConfig


class PublicAchievement(Schema):
    title: str
    reached: str


class PublicStatistic(Schema):
    """``content`` with ``pictures``: a card to draw; ``achievements`` for that one. ``through``: the last day it counts.
    ``message``: what to say when there is nothing to show."""

    key: str
    label: str
    content: CardContentOut | None
    pictures: dict[str, str]
    achievements: list[PublicAchievement]
    through: date | None
    message: str | None


class SharedProfile(Schema):
    name: str | None
    statistics: list[PublicStatistic]


class ProfilePreview(SharedProfile):
    """The page as others see it; each ``message`` says why something isn't shown."""

    left_out: list[str]
    problems: list[str]


class PublicTrackArtist(Schema):
    id: str
    name: str


class PublicTopArtist(PublicTrackArtist):
    plays: int


class PublicStatisticsOut(Schema):
    """``GET /public/users/{handle}/statistics``. The fields up to ``top_artists`` are null when the person shares only their
    Insights profile; ``insights`` is null when they don't."""

    range: str | None
    minutes: int | None
    plays: int | None
    artists: int | None
    tracks: int | None
    top_tracks: list[dict[str, Any]] | None
    top_artists: list[PublicTopArtist] | None
    insights: SharedProfile | None


# --- links ------------------------------------------------------------------------------------------------------------------------------


class LinkAsk(_In):
    """``profile``: your profile as it is (``live``). ``card``: as it is now (``snapshot``) or ``live``. ``report``: ``run_id``
    or ``dashboard_id``, as it was (``snapshot``). ``delay_days``: the last days aren't shown."""

    kind: Literal["profile", "card", "report"]
    mode: Literal["snapshot", "live"] = "snapshot"
    delay_days: int = Field(default=1, ge=0, le=365)
    card: CardAsk | None = None
    design: Design = None
    run_id: uuid.UUID | None = None
    dashboard_id: uuid.UUID | None = None
    include_imported: bool = False
    show_name: bool = False


class LinkIn(LinkAsk):
    """``expires_at`` null: in 30 days (or the server's maximum, when that is less)."""

    label: str = Field(default="", max_length=120)
    expires_at: UTCDateTime | None = None
    digest: str | None = Field(default=None, max_length=64)


class LinkUpdate(_In):
    label: str | None = Field(default=None, max_length=120)
    expires_at: UTCDateTime | None = None


class SharedBlock(Schema):
    """A chart, or a text. ``chart.svg`` and ``chart.png`` of the same number draw it."""

    title: str
    text: str | None
    chart: ChartOut | None


class SharedReportSection(Schema):
    title: str
    blocks: list[SharedBlock]


class SharedReport(Schema):
    title: str
    period: str
    sections: list[SharedReportSection]


class SharedLinkPage(Schema):
    """What a link shows: one of the three, after ``kind``. ``through``: the last day it counts."""

    kind: Literal["profile", "card", "report"]
    name: str | None
    through: date | None
    card: CardPicture | None = None
    report: SharedReport | None = None
    profile: SharedProfile | None = None


class LinkPreview(Schema):
    """Exactly what a visitor gets. ``problems``: why it can't be made."""

    page: SharedLinkPage
    digest: str
    left_out: list[SharingLeftOut]
    problems: list[str]
    hidden: list[str]


class LinkOut(Schema):
    """``state``: ``active``; ``outdated``: you hide something now that you didn't when it was made, so it opens nothing: make
    it again; ``private``: your profile is; ``off``: the server, your settings or your account don't allow it now."""

    id: uuid.UUID
    kind: Literal["profile", "card", "report"]
    label: str
    mode: Literal["snapshot", "live"]
    delay_days: int | None
    card: str | None
    title: str | None
    state: Literal["active", "outdated", "expired", "revoked", "off", "private"]
    created_at: UTCDateTime
    expires_at: UTCDateTime | None
    revoked_at: UTCDateTime | None
    last_used_on: date | None
    uses: int


class LinkMade(Schema):
    """``token`` and ``url`` are shown once: nobody can read them again."""

    link: LinkOut
    token: str
    url: str


class LinkList(Schema):
    """``available`` false: links don't work now, ``reason`` says why. ``max_days``: how long one can last here."""

    items: list[LinkOut]
    available: bool
    reason: str | None
    limit: int
    max_days: int
    next_cursor: str | None


# --- embeds -----------------------------------------------------------------------------------------------------------------------------


class EmbedOptionsIn(_In):
    card: CardAsk
    design: Design = None
    delay_days: int = Field(default=1, ge=0, le=365)
    show_name: bool = False


class EmbedOptionsOut(Schema):
    card: CardAsk
    design: CardDesignOut
    delay_days: int
    show_name: bool


class EmbedIn(_In):
    """``expires_at`` null: until it is taken away. ``allowed_domains``: sites that may frame it and read its JSON (empty: all);
    pictures can't be limited to a site."""

    name: str = Field(default="", max_length=100)
    options: EmbedOptionsIn
    allowed_domains: list[str] = Field(default_factory=list, max_length=20)
    expires_at: UTCDateTime | None = None


class EmbedUpdate(_In):
    """Only what is sent changes; ``expires_at`` null: until it is taken away."""

    name: str | None = Field(default=None, max_length=100)
    options: EmbedOptionsIn | None = None
    allowed_domains: list[str] | None = Field(default=None, max_length=20)
    expires_at: UTCDateTime | None = None


class EmbedCode(Schema):
    """Addresses, and lines to copy."""

    svg: str
    png: str
    page: str
    json_: str = Field(alias="json")
    iframe: str
    script: str
    image: str
    markdown: str

    model_config = ConfigDict(populate_by_name=True)


class EmbedOut(Schema):
    id: uuid.UUID
    name: str
    state: Literal["active", "expired", "revoked", "off"]
    options: EmbedOptionsOut | None
    allowed_domains: list[str]
    created_at: UTCDateTime
    expires_at: UTCDateTime | None
    last_used_on: date | None
    code: EmbedCode | None


class EmbedList(Schema):
    items: list[EmbedOut]
    limit: int


class EmbedCard(CardPicture):
    """``message``: what to say when there is nothing to show."""

    through: date | None
    message: str | None


class EmbedPreview(Schema):
    card: EmbedCard
    problems: list[str]
    hidden: list[str]


# --- achievements -------------------------------------------------------------------------------------------------------------------------


class AchievementSubject(Schema):
    """The album, artist, genre or track it is about."""

    kind: Literal["album", "artist", "genre", "track"]
    id: uuid.UUID
    label: str
    image: str | None


class AchievementOut(Schema):
    """``basis`` ``history``: it rests on imported plays, too. ``subject`` null: a plain count, or not in the library any
    more. ``outside``: others may see it (``public`` is counted anew for them). ``drill``: opens the plays of that day
    (``ItemsRequest``)."""

    id: uuid.UUID
    key: str
    family: str
    title: str
    detail: str
    reached_on: date
    value: float | None
    basis: Literal["native", "history"]
    seen: bool
    subject: AchievementSubject | None
    outside: bool
    drill: dict[str, Any]


class AchievementFamily(Schema):
    key: str
    label: str
    description: str
    count: int


class AchievementList(Schema):
    """``enabled`` false: they are turned off (preferences ``achievements``). ``ready`` false: they weren't counted yet.
    ``note``: how they differ from Time Machine's milestones."""

    enabled: bool
    ready: bool
    items: list[AchievementOut]
    unseen: int
    families: list[AchievementFamily]
    note: str
    next_cursor: str | None


class AchievementsSeen(_In):
    """``ids`` null: all of them."""

    ids: list[uuid.UUID] | None = Field(default=None, max_length=200)


class AchievementsMarked(Schema):
    marked: int
    unseen: int
