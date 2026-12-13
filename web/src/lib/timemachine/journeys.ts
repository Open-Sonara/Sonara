/**
 * Sonara Time Machine (Phase 41), W2: artists in your history and an artist's journey (docs/API.md "Time Machine →
 * Artists"): your most played artists for a period (credited like Statistics; plays of recordings not in your library
 * are counted, never named), and your history with one artist: first and last known listen, plays per month, the peak
 * quarter, how each year changed, top recordings and albums, versions played, forgotten favorites of theirs, Sonara
 * Watch releases since your last listen, and the artist's release order beside the order you discovered them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { formatDay } from "./format";
import { monthLabel, precisionNote } from "./lists";
import { timeMachineKeys } from "./realtime";
import type { Period, TimeMachineItem } from "./types";

const enc = encodeURIComponent;

export interface HistoryArtist {
  id: string;
  name: string;
  plays: number;
  listened_ms: number;
  recordings: number;
  share: number;
  first_played_on: string | null;
  last_played_on: string | null;
}

export interface ArtistPage {
  items: HistoryArtist[];
  total: number;
  hidden: number;
  unmatched_plays: number;
  unmatched_label: string | null;
  offset: number;
  limit: number;
  period: Period | null;
}

export interface KnownListen {
  day: string;
  precision: string;
  recording_key?: string;
}

export interface JourneyAlbum {
  id: string;
  title: string;
  plays: number;
  listened_ms: number;
  /** A release date (`YYYY-MM-DD`) or year, when known. */
  release: string | null;
  first_known_listen: { day: string; precision: string };
}

export interface JourneyRelease {
  release_group_id: string;
  title: string;
  date: string | null;
  date_precision: string | null;
  primary_type: string | null;
  lifecycle: string | null;
  album_id: string | null;
  listened: false;
  label: string;
}

export type JourneyMode = "history" | "introduction" | "favorite_era" | "forgotten" | "then_and_now";

export interface Journey {
  artist: { id: string; name: string };
  plays: number;
  listened_ms: number;
  recordings: number;
  first_known_listen: KnownListen | null;
  last_known_listen: KnownListen | null;
  timeline: { month: string; plays: number; listened_ms: number; recordings: number }[];
  timeline_truncated?: boolean;
  top_recordings: TimeMachineItem[];
  top_albums: JourneyAlbum[];
  peak_quarter: { label: string; start: string; end: string; plays: number; period: string } | null;
  years: { year: number; plays: number; change: "more" | "less" | null }[];
  version_types: { slug: string; plays: number }[];
  forgotten: TimeMachineItem[];
  releases_after_last_listen: JourneyRelease[];
  release_chronology: { id: string; title: string; release: string | null }[];
  discovery_chronology: { id: string; title: string; first_known_listen: { day: string; precision: string } }[];
  /** Recording keys for soundtracks (Soundtracks' `artist_journey` strategy). */
  modes: Partial<Record<JourneyMode, string[]>>;
  labels?: Record<string, string>;
}

export const journeysApi = {
  artists: ({ period, limit, offset }: { period?: string | null; limit?: number; offset?: number } = {}) =>
    api.get<ArtistPage>("/timemachine/artists", { query: { period: period || undefined, limit, offset } }),
  journey: (id: string) => api.get<Journey>(`/timemachine/artists/${enc(id)}/journey`),
  /** Whether the person has a known play of the artist (cheap: the artist page's "Your history" link). */
  hasHistory: (id: string) => api.get<{ artist_id: string; has_history: boolean }>(`/timemachine/artists/${enc(id)}/has-history`),
};

export const journeyKeys = {
  artists: (period: string | null) => [...timeMachineKeys.all, "artists", "list", period ?? "all"] as const,
  journey: (id: string) => [...timeMachineKeys.all, "artists", "journey", id] as const,
  hasHistory: (id: string) => [...timeMachineKeys.all, "artists", "has-history", id] as const,
};

/** "First known listen: 3 May 2019" (with how precise the date is when it's coarse). */
export function knownListenText(label: string, listen: { day: string; precision?: string } | null | undefined): string | null {
  if (!listen?.day) return null;
  const note = precisionNote(listen.precision);
  return `${label}: ${formatDay(listen.day, "long")}${note ? ` (${note})` : ""}`;
}

/** A release date or year as written: "1997", "May 1997", "12 May 1997". */
export function releaseText(release: string | null | undefined): string {
  if (!release) return "Release date unknown";
  if (/^\d{4}$/.test(release)) return release;
  if (/^\d{4}-\d{2}$/.test(release)) return monthLabel(release);
  if (/^\d{4}-\d{2}-\d{2}/.test(release)) return formatDay(release.slice(0, 10), "long");
  return release;
}

/** How a year compared with the one before: "More than the year before" / "Less than the year before". */
export const CHANGE_TEXT: Record<"more" | "less", string> = {
  more: "More than the year before",
  less: "Less than the year before",
};

/** The soundtracks an artist's journey can make (Soundtracks' `artist_journey` strategy), with what each holds. */
export const JOURNEY_MODES: { mode: JourneyMode; label: string; description: string }[] = [
  { mode: "history", label: "My history with this artist", description: "Everything of theirs you played, most played first." },
  { mode: "introduction", label: "The songs that introduced me", description: "Their recordings in the order you first listened to them." },
  { mode: "favorite_era", label: "My favorite era of this artist", description: "What you played most in your busiest three months with them." },
  { mode: "forgotten", label: "Forgotten recordings", description: "Their recordings you played a lot and not for a long time." },
  { mode: "then_and_now", label: "Then and now", description: "Your most played of theirs from your first year with them and the last 90 days, then what they released later, as suggestions." },
];

/** Bars for the monthly timeline: each month's share of the busiest month (0–1). */
export function timelineHeights(timeline: readonly { plays: number }[]): number[] {
  const max = Math.max(0, ...timeline.map((m) => m.plays));
  return timeline.map((m) => (max > 0 ? m.plays / max : 0));
}

/** The timeline's years (for axis labels): the index of each January, or of the first month. */
export function yearTicks(timeline: readonly { month: string }[]): { index: number; year: string }[] {
  const out: { index: number; year: string }[] = [];
  timeline.forEach((m, index) => {
    if (index === 0 || m.month.endsWith("-01")) out.push({ index, year: m.month.slice(0, 4) });
  });
  return out;
}

/** A stretch of months without known plays between two months with plays: `start`…`end`, and the month plays came back. */
export interface QuietPeriod {
  start: string;
  end: string;
  months: number;
  back: string;
}

/**
 * Quiet periods in an artist's timeline: runs of at least `minMonths` months with no known plays between months with
 * plays, each with the month you came back. "No known plays": Sonara may not have history for those months.
 */
export function quietPeriods(timeline: readonly { month: string; plays: number }[], minMonths = 3): QuietPeriod[] {
  const out: QuietPeriod[] = [];
  let runStart = -1;
  let seenPlays = false;
  timeline.forEach((m, i) => {
    if (m.plays > 0) {
      if (seenPlays && runStart >= 0 && i - runStart >= minMonths) {
        out.push({ start: timeline[runStart].month, end: timeline[i - 1].month, months: i - runStart, back: m.month });
      }
      seenPlays = true;
      runStart = -1;
    } else if (seenPlays && runStart < 0) {
      runStart = i;
    }
  });
  return out;
}

/** The month with the most plays (the earliest of equal months), or null. */
export function busiestMonth(timeline: readonly { month: string; plays: number }[]): { month: string; plays: number } | null {
  let best: { month: string; plays: number } | null = null;
  for (const m of timeline) if (m.plays > 0 && (!best || m.plays > best.plays)) best = m;
  return best;
}

/** A listening era (`GET /timemachine/eras`) as far as an artist journey needs it. */
export interface EraSummary {
  id: string;
  spec: string;
  title: string;
  start_day: string;
  end_day: string;
  status: string;
  signals?: { top_artists?: { items?: { key: string; label: string | null; plays: number; share: number }[] } };
}

/** Your listening eras in which this artist was among the top artists, with their share of the era's plays. */
export function erasOfArtist(eras: readonly EraSummary[], artistId: string): { era: EraSummary; share: number; plays: number }[] {
  const out: { era: EraSummary; share: number; plays: number }[] = [];
  for (const era of eras) {
    const found = era.signals?.top_artists?.items?.find((i) => i.key === artistId);
    if (found && found.plays > 0) out.push({ era, share: found.share, plays: found.plays });
  }
  return out;
}

export const erasApi = {
  /** Proposed and accepted eras (the server's default), oldest first. */
  list: () => api.get<{ items: EraSummary[] }>("/timemachine/eras"),
};

export const journeyErasKey = [...timeMachineKeys.eras, "for-journeys"] as const;

/** A soundtrack made from a journey (`POST /timemachine/mixes/generate`, strategy `artist_journey`). */
export interface JourneyMix {
  mix: { id: string; name: string };
  snapshot: { items: TimeMachineItem[]; total: number; hidden: number };
}

export const journeyMixApi = {
  generate: (artistId: string, journey: JourneyMode, name: string) =>
    api.post<JourneyMix | { job: { id: string; status: string } }>("/timemachine/mixes/generate", { strategy: "artist_journey", artist_id: artistId, journey, name }),
  get: (mixId: string) => api.get<JourneyMix>(`/timemachine/mixes/${enc(mixId)}`),
};
