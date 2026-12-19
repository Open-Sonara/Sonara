/** Sonara Insights (Phase 43), W5: answers of the server for the tests of cards, shares, links and the public profile. */
import { ApiError } from "@/lib/api/errors";
import type { CardContent, CardDesign, CardDesignSummary, CardKindInfo, CardOptions, CardPreview, ChartOut, Embed, InsightsLink, InsightsProfile, KeptCardDetail, LinkList, LinkPreview, Share, SharedLinkPage, SharePreview } from "./types";

export const INK: CardDesign = {
  format: "square",
  layout: "stack",
  align: "left",
  artwork: "tile",
  colors: { background: ["#101318", "#231815"], angle: 160, text: "#ffffff", accent: "#ff7a3d" },
  show_period: true,
  show_name: false,
  show_mark: true,
};

export function cardContent(over: Partial<CardContent> = {}): CardContent {
  return {
    kind: "top_artists",
    heading: "Top artists",
    period: "November 2026",
    name: "",
    lead: null,
    number: null,
    entries: [
      { title: "Nina Simone", detail: "", value: "46 plays", picture: null, part: 1 },
      { title: "فيروز", detail: "", value: "19 plays", picture: null, part: 0.4 },
    ],
    facts: [],
    chart: null,
    backdrop: null,
    notes: [],
    ...over,
  };
}

export const KINDS: CardKindInfo[] = [
  { key: "top_artists", label: "Top artists", description: "Up to ten artists.", about: null, outside: true, ranking: true },
  { key: "listening_time", label: "Listening time", description: "How long you listened.", about: null, outside: true, ranking: false },
  { key: "achievement", label: "Achievement", description: "One you reached.", about: "achievement", outside: true, ranking: false },
  { key: "blend", label: "Blend", description: "A Blend you are in.", about: "blend", outside: false, ranking: false },
];

export function designSummary(over: Partial<CardDesignSummary> = {}): CardDesignSummary {
  return { ref: "ink", name: "Ink", description: "", own: false, is_default: true, design: INK, ...over };
}

export const cardOptions = (over: Partial<CardOptions> = {}): CardOptions => ({ kinds: KINDS, designs: [designSummary()], ...over });

export function cardPreview(over: Partial<CardPreview> = {}): CardPreview {
  return {
    content: cardContent(),
    pictures: {},
    design: INK,
    changed: [],
    reason: null,
    message: null,
    first_day: "2026-11-01",
    last_day: "2026-11-30",
    basis: { plays: 121, listened_ms: 1, imported_plays: 0, unknown_length: 0, coverage: null, estimated: false },
    hidden: ["Plays of private sessions."],
    notes: [],
    ...over,
  };
}

export function keptCard(over: Partial<KeptCardDetail> = {}): KeptCardDetail {
  return {
    id: "0190a000-0000-7000-8000-00000000000c",
    kind: "top_artists",
    title: "Top artists, November 2026",
    created_at: "2026-12-01T10:00:00Z",
    origin: "user",
    first_day: "2026-11-01",
    last_day: "2026-11-30",
    ask: { kind: "top_artists", period: { preset: "last_month" }, limit: 5 },
    content: cardContent(),
    basis: cardPreview().basis,
    design: INK,
    pictures: {},
    notes: [],
    ...over,
  };
}

export function share(over: Partial<Share> = {}): Share {
  return {
    id: "0190a000-0000-7000-8000-000000000001",
    kind: "dashboard",
    title: "My listening",
    state: "active",
    role: null,
    people: [{ id: "b", username: "ben", display_name: "Ben" }],
    permissions: [],
    created_at: "2026-12-10T10:00:00Z",
    expires_at: null,
    revoked_at: null,
    ...over,
  };
}

export function link(over: Partial<InsightsLink> = {}): InsightsLink {
  return {
    id: "0190a000-0000-7000-8000-000000000002",
    kind: "card",
    label: "For the forum",
    mode: "snapshot",
    delay_days: 1,
    card: "top_artists",
    title: null,
    state: "active",
    created_at: "2026-12-10T10:00:00Z",
    expires_at: "2027-01-17T10:00:00Z",
    revoked_at: null,
    last_used_on: null,
    uses: 0,
    ...over,
  };
}

export const linkList = (over: Partial<LinkList> = {}): LinkList => ({ items: [], next_cursor: null, available: true, reason: null, limit: 20, max_days: 365, ...over });

export function embed(over: Partial<Embed> = {}): Embed {
  const at = "/api/v1/public/insights/embeds/ins_x";
  return {
    id: "0190a000-0000-7000-8000-000000000003",
    name: "",
    state: "active",
    options: { card: { kind: "favorite_artist", period: { preset: "last_365" } }, design: INK, delay_days: 7, show_name: false },
    allowed_domains: ["music.example"],
    created_at: "2026-12-10T10:00:00Z",
    expires_at: null,
    last_used_on: null,
    code: { svg: `${at}.svg`, png: `${at}.png`, page: at, json: `${at}.json`, iframe: `<iframe src="${at}"></iframe>`, script: `<script async src="${at}.js"></script>`, image: `<img src="${at}.png" alt="">`, markdown: `![](${at}.png)` },
    ...over,
  };
}

export function sharePreview(over: Partial<SharePreview> = {}): SharePreview {
  return {
    kind: "setup",
    title: "My listening",
    content: { setup: { kind: "dashboard", name: "My listening", description: "", file: {} } },
    digest: "first",
    permissions: [],
    left_out: [],
    problems: [],
    hidden: [],
    ...over,
  };
}

export function chartOut(over: Partial<ChartOut> = {}): ChartOut {
  return {
    kind: "bars",
    title: "Days of the week",
    subtitle: "",
    unit: "plays",
    labels: ["Mon", "Tue"],
    series: [{ label: "Plays", values: [3, null], unit: null, unknown: null }],
    ranks: [],
    details: [],
    pictures: [],
    moves: [],
    previous: [],
    compared: "",
    trend: [],
    ordered: true,
    estimated: false,
    target: null,
    target_label: "",
    whole: null,
    unknown: "",
    percentages: true,
    week_start: 0,
    header: "Day",
    notes: [],
    ...over,
  };
}

export function linkPage(over: Partial<SharedLinkPage> = {}): SharedLinkPage {
  return { kind: "card", name: null, through: "2026-12-17", card: { content: cardContent(), pictures: {}, design: INK, name: null }, report: null, profile: null, ...over };
}

export const reportPage = (): SharedLinkPage =>
  linkPage({
    kind: "report",
    name: "Ana",
    card: null,
    report: { title: "My year", period: "1 January to 17 December 2026", sections: [{ title: "When", blocks: [{ title: "Days of the week", text: null, chart: chartOut() }, { title: "", text: "A **good** year.", chart: null }] }] },
  });

export const profilePage = (): SharedLinkPage =>
  linkPage({
    kind: "profile",
    through: null,
    card: null,
    profile: {
      name: "Ana",
      statistics: [
        { key: "top_artists", label: "Top artists", content: cardContent(), pictures: {}, achievements: [], through: "2026-12-17", message: null },
        { key: "achievements", label: "Achievements", content: null, pictures: {}, achievements: [{ title: "1,000 plays", reached: "August 2026" }], through: null, message: null },
        { key: "genres", label: "Genres", content: null, pictures: {}, achievements: [], through: null, message: "There isn't enough to show here yet." },
      ],
    },
  });

export const linkPreview = (over: Partial<LinkPreview> = {}): LinkPreview => ({ page: linkPage(), digest: "first", left_out: [], problems: [], hidden: [], ...over });

export function insightsProfile(over: Partial<InsightsProfile> = {}): InsightsProfile {
  return {
    visibility: "private",
    config: { period: { preset: "last_365" }, delay_days: 1, include_imported: false, show_name: true, statistics: {} },
    statistics: [
      { key: "listening_time", label: "Listening time", description: "How long you listened." },
      { key: "top_artists", label: "Top artists", description: "Up to ten artists." },
      { key: "achievements", label: "Achievements", description: "The ones that are plain counts." },
    ],
    handle: null,
    available: true,
    reason: null,
    left_out: [],
    ...over,
  };
}

export const changed = (): ApiError => new ApiError({ status: 409, code: "conflict", message: "It changed.", details: { reason: "changed" } });
export const notFound = (): ApiError => new ApiError({ status: 404, code: "not_found", message: "Not found" });
