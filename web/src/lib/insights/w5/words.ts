/**
 * Sonara Insights (Phase 43), W5: what shares, links, embeds and cards are called and what their states mean. Everything the
 * server says in sentences (why something is left out, what is hidden) is shown as it says it, not from here.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatDate } from "@/lib/utils/format";
import { PRESET_LABELS } from "../period";
import type { Preset } from "../types";
import type { CardFormat, CardKind, Embed, InsightsLink, LinkKind, LinkState, OutsidePeriod, Person, ShareKind, Visibility } from "./types";

export const SHARE_KINDS: Record<ShareKind, string> = { report: "Report", dashboard: "Dashboard", setup: "Setup", card: "Card" };
export const LINK_KINDS: Record<LinkKind, string> = { profile: "Profile", card: "Card", report: "Report" };

export const CARD_KINDS: Record<CardKind, string> = {
  favorite_track: "Favorite track",
  favorite_artist: "Favorite artist",
  top_tracks: "Top tracks",
  top_artists: "Top artists",
  listening_time: "Listening time",
  genres: "Genres",
  heatmap: "Days and hours",
  discovery: "Discoveries",
  achievement: "Achievement",
  taste_profile: "Taste profile",
  blend: "Blend",
};

export const FORMATS: Record<CardFormat, { label: string; size: string; width: number; height: number }> = {
  story: { label: "Tall", size: "1080 × 1920", width: 1080, height: 1920 },
  square: { label: "Square", size: "1080 × 1080", width: 1080, height: 1080 },
  wide: { label: "Wide", size: "1200 × 630", width: 1200, height: 630 },
};

export const STATES: Record<LinkState, { label: string; detail: string }> = {
  active: { label: "Shared", detail: "" },
  outdated: { label: "Closed", detail: "You hide something now that you didn’t hide then, so nobody sees this. Share it again." },
  expired: { label: "Ended", detail: "Its time is over." },
  revoked: { label: "Stopped", detail: "You stopped sharing it." },
  off: { label: "Closed", detail: "Nobody sees this now: this server, your settings or your account don’t allow it." },
  private: { label: "Closed", detail: "Your profile is private, so this opens nothing." },
};

/** Whether nothing opens it any more, whatever the person changes. */
export const isOver = (state: LinkState): boolean => state === "revoked" || state === "expired";

export const VISIBILITIES: Record<Visibility, { label: string; detail: string }> = {
  private: { label: "Private", detail: "Only you. Links to it open nothing." },
  unlisted: { label: "Only with a link", detail: "People you give a link to. It’s in no list and at no other address." },
  public: { label: "Public", detail: "People with a link, and everybody who knows your handle: websites and apps can read it at your public address." },
};

/** "with today", "without the last day", "without the last 7 days": a part of a line. */
export function delayText(days: number): string {
  if (days === 0) return "with today";
  return days === 1 ? "without the last day" : `without the last ${days} days`;
}

export const DELAYS: readonly number[] = [0, 1, 2, 7, 14, 30, 90];
const DELAY_LABELS: Record<number, string> = { 0: "Nothing, today too", 1: "The last day", 7: "The last week" };
export const delayLabel = (days: number): string => DELAY_LABELS[days] ?? `The last ${days} days`;
/** The delays to offer, with one somebody set some other way. */
export function delayOptions(current: number): { value: string; label: string }[] {
  const days = DELAYS.includes(current) ? [...DELAYS] : [...DELAYS, current].sort((a, b) => a - b);
  return days.map((d) => ({ value: String(d), label: delayLabel(d) }));
}

/** What a link is: the label its owner gave it, or what it shows. */
export function linkName(link: Pick<InsightsLink, "label" | "kind" | "card" | "title">): string {
  if (link.label) return link.label;
  if (link.title) return link.title;
  if (link.kind === "card" && link.card) return CARD_KINDS[link.card] ?? LINK_KINDS.card;
  return link.kind === "profile" ? "Your profile" : LINK_KINDS[link.kind];
}

export function linkNature(link: Pick<InsightsLink, "kind" | "mode" | "delay_days">): string {
  if (link.kind === "profile") return "Your profile as it is";
  if (link.mode === "snapshot") return `${LINK_KINDS[link.kind]}, as it was then`;
  return `${LINK_KINDS[link.kind]}, kept up to date${link.delay_days === null ? "" : `, ${delayText(link.delay_days)}`}`;
}

export function usedText(link: Pick<InsightsLink, "uses" | "last_used_on">, day: (iso: string) => string): string {
  if (!link.last_used_on || link.uses === 0) return "not opened yet";
  return `opened ${link.uses === 1 ? "once" : `${link.uses.toLocaleString("en-US")} times`}, last on ${day(link.last_used_on)}`;
}

export const embedName = (embed: Pick<Embed, "name" | "options">): string => embed.name || (embed.options ? CARD_KINDS[embed.options.card.kind] : "Card");

export const personLabel = (person: Person): string => person.display_name || person.username;

/** Who has a share: "Ana", "Ana and Ben", "Ana, Ben and 3 more", "Everyone with the role Member". */
export function withWhom(people: readonly Person[], role: string | null, roleName: (code: string) => string): string {
  if (role) return `Everyone with the role ${roleName(role)}`;
  const names = people.map(personLabel);
  if (names.length === 0) return "Nobody any more";
  if (names.length <= 2) return names.join(" and ");
  return names.length === 3 ? `${names[0]}, ${names[1]} and ${names[2]}` : `${names[0]}, ${names[1]} and ${names.length - 2} more`;
}

/** "ends Jan 17, 2027", "ended Jan 2, 2026", "until you stop it": a part of a line. */
export function endText(expires: string | null, now = Date.now()): string {
  if (!expires) return "until you stop it";
  return `${new Date(expires).getTime() <= now ? "ended" : "ends"} ${formatDate(expires)}`;
}

/** How long something is shared; "dates" lets a day be chosen. */
export const DURATIONS: readonly { value: string; label: string; days: number }[] = [
  { value: "1", label: "1 day", days: 1 },
  { value: "7", label: "1 week", days: 7 },
  { value: "30", label: "30 days", days: 30 },
  { value: "90", label: "90 days", days: 90 },
  { value: "365", label: "1 year", days: 365 },
];

export function endOf(days: number, now = Date.now()): string {
  return new Date(now + days * 86_400_000).toISOString();
}

/** The presets that make sense for something others see: whole periods, and the recent ones. */
export const OUTSIDE_PRESETS: readonly Preset[] = ["last_7", "last_30", "last_90", "last_365", "last_week", "last_month", "last_quarter", "last_year", "month", "quarter", "year", "lifetime"];

/** A calendar year as dates ("2025"); null when they aren't one. */
export function yearOf(period: OutsidePeriod): number | null {
  if (!("from" in period)) return null;
  const year = period.from.slice(0, 4);
  return period.from === `${year}-01-01` && period.to === `${year}-12-31` ? Number(year) : null;
}

export const presetLabel = (preset: Preset): string => PRESET_LABELS[preset];

/** A file name from a title: "Top tracks, March 2026" → "top-tracks-march-2026". */
export function fileName(title: string, extension: string): string {
  const name = title
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);
  return `${name || "sonara-card"}.${extension}`;
}

/** The lines of an embed with this server's address, where the server doesn't know its own (`SONARA_PUBLIC_URL`). */
export function withOrigin(text: string, origin: string): string {
  // Only where the address starts: "https://music.example/api/v1/…" has its server already.
  return text.replace(/(^|["'(\s=])\/api\/v1\//g, `$1${origin}/api/v1/`);
}
