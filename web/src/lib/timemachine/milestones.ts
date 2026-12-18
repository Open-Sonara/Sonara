/**
 * Sonara Time Machine (Phase 41), W2: milestones and first known listens (docs/API.md "Time Machine → Milestones and
 * first known listens"). Milestones are stored and verified: the first known play, the 100th to 100,000th play, the
 * busiest day, the longest session, first known listens of artists and genres, the first dated favorite and the first
 * playlist you made. "First known" because Sonara only knows the history it has: an older import can move a milestone
 * earlier (it keeps its id). First known listens of tracks, albums and artists per period are computed on demand.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime } from "@/lib/api/types";
import { formatDay, formatListening } from "./format";
import { playsText, precisionNote, type StoredPage } from "./lists";
import { timeMachineKeys } from "./realtime";
import type { Period, TimeMachineItem } from "./types";

const enc = encodeURIComponent;

export const MILESTONE_KINDS = [
  "first_event",
  "plays_100",
  "plays_1000",
  "plays_10000",
  "plays_100000",
  "first_favorite",
  "first_playlist",
  "first_artist",
  "first_genre",
  "top_day",
  "longest_session",
] as const;
export type MilestoneKind = (typeof MILESTONE_KINDS)[number];

/** Filter groups the page offers (each a set of kinds). */
export const MILESTONE_GROUPS: { value: string; label: string; kinds: MilestoneKind[] | null }[] = [
  { value: "all", label: "All milestones", kinds: null },
  { value: "plays", label: "Play counts", kinds: ["first_event", "plays_100", "plays_1000", "plays_10000", "plays_100000"] },
  { value: "artists", label: "Artists and genres", kinds: ["first_artist", "first_genre"] },
  { value: "days", label: "Days and sessions", kinds: ["top_day", "longest_session"] },
  { value: "library", label: "Favorites and playlists", kinds: ["first_favorite", "first_playlist"] },
];

export interface Milestone {
  id: string;
  kind: MilestoneKind | (string & {});
  /** The kind's title ("100th play"). */
  title: string;
  /** What it's about (an artist's or genre's name, a playlist's name), or the title again. */
  label: string | null;
  subject_kind: string;
  subject_id: string | null;
  /** The local day it happened. */
  day: string;
  /** The exact time (UTC) when known; null for milestones known only to the day. */
  occurred_at: ISODateTime | null;
  precision: "second" | "minute" | "day" | (string & {});
  first_known: boolean;
  source_key: string | null;
  /** Imported listening history reached it (it isn't only Sonara's own plays). */
  imported: boolean;
  evidence: Record<string, unknown>;
  /** The recording, for play milestones. */
  item: TimeMachineItem | null;
  notified_at: ISODateTime | null;
  track_id?: string;
  album_id?: string;
  artist_id?: string;
}

export type MilestonePage = StoredPage<Milestone>;

export interface MilestoneQuery {
  period?: string | null;
  kinds?: readonly string[] | null;
  limit?: number;
  offset?: number;
}

export type FirstListenKind = "tracks" | "albums" | "artists";

export interface FirstKnown {
  day: string;
  precision: string;
  at?: ISODateTime | null;
}

export type FirstListenTrack = TimeMachineItem & { first_known: FirstKnown };
export interface FirstListenAlbum {
  id: string;
  title: string;
  artist: string | null;
  first_recording_key: string;
  first_known: FirstKnown;
}
export interface FirstListenArtist {
  id: string;
  name: string | null;
  first_recording_key: string;
  first_known: FirstKnown;
}

interface FirstListensBase {
  period: Period;
  first_known: true;
  total: number;
  hidden: number;
  offset: number;
  limit: number;
}
export type FirstListensTracks = FirstListensBase & { kind: "tracks"; items: FirstListenTrack[]; unmatched: number };
export type FirstListensAlbums = FirstListensBase & { kind: "albums"; items: FirstListenAlbum[] };
export type FirstListensArtists = FirstListensBase & { kind: "artists"; items: FirstListenArtist[] };
export type FirstListens = FirstListensTracks | FirstListensAlbums | FirstListensArtists;

/** Rewind's "Milestones" card (`rewind.report`: the milestones inside the report's period). */
export interface MilestonesCard {
  type: "milestones";
  title: string;
  items: Milestone[];
  first_artists: number;
  first_genres: number;
  note: string;
}

export const milestonesApi = {
  list: ({ period, kinds, limit, offset }: MilestoneQuery = {}) =>
    api.get<MilestonePage>("/timemachine/milestones", { query: { period: period || undefined, kind: kinds?.length ? kinds.join(",") : undefined, limit, offset } }),
  firstListens: (period: string, kind: FirstListenKind, { limit, offset }: { limit?: number; offset?: number } = {}) =>
    api.get<FirstListens>("/timemachine/first-listens", { query: { period, kind, limit, offset } }),
};

export const milestoneKeys = {
  all: [...timeMachineKeys.all, "milestones"] as const,
  list: (q: Omit<MilestoneQuery, "offset">) => [...timeMachineKeys.all, "milestones", q] as const,
  firstListens: (period: string, kind: FirstListenKind) => [...timeMachineKeys.all, "first-listens", period, kind] as const,
};

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** The milestone's heading: "100th play", "First known listen of an artist: Björk". */
export function milestoneHeading(m: Pick<Milestone, "title" | "label">): string {
  if (!m.label || m.label === m.title) return m.title;
  return `${m.title}: ${m.label}`;
}

/** When it happened, in words: "3 May 2019" (with "known only to the day" when that's all that's known). */
export function milestoneWhen(m: Pick<Milestone, "day" | "precision">): string {
  const note = precisionNote(m.precision);
  return `${formatDay(m.day, "long")}${note ? ` (${note})` : ""}`;
}

/** What it rests on, from its evidence: the busiest day's plays, the longest session's length, a play count. */
export function milestoneDetail(m: Pick<Milestone, "kind" | "evidence">): string | null {
  const e = m.evidence ?? {};
  if (m.kind === "top_day") {
    const plays = num(e.plays);
    const listened = num(e.listened_ms);
    return plays !== null ? `${listened ? `${formatListening(listened)}, ` : ""}${playsText(plays)} that day` : null;
  }
  if (m.kind === "longest_session") {
    const minutes = num(e.minutes);
    const plays = num(e.plays);
    const parts: string[] = [];
    if (minutes !== null) parts.push(minutes >= 90 ? `${Math.floor(minutes / 60)} h ${Math.round(minutes % 60)} min` : `${Math.round(minutes)} min`);
    if (plays !== null) parts.push(playsText(plays));
    return parts.length ? parts.join(", ") : null;
  }
  if (m.kind === "first_favorite" && typeof e.entity_type === "string") {
    return { track: "A track", album: "An album", artist: "An artist", playlist: "A playlist" }[e.entity_type] ?? null;
  }
  return null;
}

/** Where it came from: "From imported listening history" or "From plays in Sonara". */
export function milestoneSource(m: Pick<Milestone, "imported" | "kind">): string | null {
  if (m.kind === "first_favorite" || m.kind === "first_playlist") return null;
  return m.imported ? "Includes imported listening history" : "From plays in Sonara";
}

/**
 * Where a milestone's subject lives in the app, or null: the library artist, album or track it names (`artist_id`,
 * `album_id`, `track_id`; an artist's first known listen opens their journey when that page is built) or the playlist.
 */
export function milestoneHref(
  m: Pick<Milestone, "kind" | "subject_id" | "evidence" | "track_id" | "album_id" | "artist_id">,
  journeys: boolean,
): string | null {
  if (m.artist_id) return m.kind === "first_artist" && journeys ? `/time-machine/artists/${enc(m.artist_id)}` : `/artists/${enc(m.artist_id)}`;
  if (m.album_id) return `/albums/${enc(m.album_id)}`;
  if (m.track_id) return `/tracks/${enc(m.track_id)}`;
  const playlist = m.kind === "first_playlist" || (m.kind === "first_favorite" && m.evidence?.entity_type === "playlist");
  return playlist && m.subject_id ? `/playlists/${enc(m.subject_id)}` : null;
}

/** "First known listen: 3 May 2019" for a first-listen row (with the precision when it's coarse). */
export function firstKnownText(first: FirstKnown | null | undefined): string | null {
  if (!first?.day) return null;
  const note = precisionNote(first.precision);
  return `First known listen: ${formatDay(first.day, "long")}${note ? ` (${note})` : ""}`;
}

/** Milestones grouped by year (they come oldest first), for browsing them chronologically. */
export function byYear<T extends { day: string }>(items: readonly T[]): { year: string; items: T[] }[] {
  const groups: { year: string; items: T[] }[] = [];
  for (const item of items) {
    const year = item.day.slice(0, 4);
    const last = groups[groups.length - 1];
    if (last && last.year === year) last.items.push(item);
    else groups.push({ year, items: [item] });
  }
  return groups;
}
