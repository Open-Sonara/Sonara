/**
 * Sonara Blend (Phase 42), W3: what happened in a Blend: its statistics, what people found through each other, how it
 * changed (`GET /blends/{id}/history`), the playlist on a day, reconstructions from listening history, and Blend Rewind.
 * Everything here is filtered by the server for the person asking and follows everyone's switches as they are now.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { RewindArtistSnap, RewindTrackSnap } from "@/lib/api/types";
import type { BlendPlaylistHead, BlendShares, BlendTrackItem, ReconstructionCoverage } from "./items";
import { blendKeys } from "./keys";
import type { BlendItem, BlendJob, BlendPerson, BlendWarning } from "./types";

// --- shapes ------------------------------------------------------------------------------------------------------------

export interface BlendPeriod {
  kind: "lifetime" | "year" | "month" | "days";
  key: string;
  label: string;
  first_day: string;
  last_day: string;
  finished: boolean;
  tz: string;
}

/** "3 of 4 participants" are in the numbers. */
export interface Counted {
  participants: number;
  of: number;
}

/** People who aren't named to you, added up (`participants`: how many), or null when there are none. */
export type Others = ({ participants: number } & Record<string, number | null>) | null;

export interface ModuleStatisticsCard {
  label: string;
  value: string | number;
  detail: string | null;
  person: BlendPerson | null;
}

/** What an extension of the kind `statistics` adds (asked once a day; it doesn't follow the period). */
export interface ModuleStatistics {
  module_id: string;
  module_name: string | null;
  key: string;
  label: string;
  as_of: ISODateTime | null;
  warning: BlendWarning | null;
  cards: ModuleStatisticsCard[];
}

/** Numbers about the group need three people with a part in them; with fewer there is only the reason (Phase 43, 58.32). */
export type OfGroup<T> = { people: number } & (({ reason: null } & T) | { reason: "too_few_people" });

/** What the group does together. It is never about one person, and names nobody. */
export interface BlendGroup {
  needs: number;
  genre_exploration: OfGroup<{ genres: number; months: { month: string; people: number; genres: number | null; new_genres: number | null }[]; known: number }>;
  recording_preferences: OfGroup<{ kinds: { id: string; name: string; plays: number; share: number }[]; others: { plays: number; share: number } | null; known: number }>;
  playlist: OfGroup<{ recordings: number; played: number; played_by_several: number; average_share: number | null }>;
  discoveries: OfGroup<{ found: number; kept: number; success_rate: number | null; needs_found: number; recordings: number; found_by_several: number }>;
  representation: OfGroup<{ balance: "even" | "mostly_even" | "uneven" | null; equal_share: number; yours: number | null }>;
  milestones: { kind: string; value: number | null; day: string; text: string }[];
}

export interface BlendStatistics {
  period: BlendPeriod;
  counted: Counted;
  totals: { plays: number; listened_ms: number; recordings: number; listeners: number; added: number; likes: number; dislikes: number };
  most_played: { items: (BlendItem & { plays: number; listeners: number })[]; hidden: number };
  artists: { id: string; name: string; artwork_url: string | null; plays: number; listeners: number }[];
  genres: { id: string; name: string; plays: number; listeners: number; share: number }[];
  months: { month: string; plays: number; listened_ms: number }[];
  people: { person: BlendPerson; plays: number | null; listened_ms: number | null; playlist_share: number; added: number; votes: number }[];
  others: Others;
  /** Statistics from extensions (servers from integration part 1 on). */
  modules?: ModuleStatistics[];
  /** Servers from Phase 43 on. */
  group?: BlendGroup;
  note: string;
}

export type InfluenceKind = "first_play" | "liked" | "personal_favorite" | "later_play" | "artist_growth" | "genre_growth";

export interface InfluenceItem {
  id: string;
  kind: InfluenceKind;
  certainty: "confirmed" | "inferred";
  day: string;
  listener: BlendPerson;
  introducers: BlendPerson[];
  subject:
    | { type: "recording"; recording: BlendItem }
    | { type: "artist"; artist: { id: string; name: string; artwork_url: string | null } }
    | { type: "genre"; genre: { id: string; name: string } };
  evidence: { plays?: number; days_after?: number; before?: number; after?: number };
  text: string;
}

export interface InfluencePage {
  items: InfluenceItem[];
  hidden: number;
  next_cursor: string | null;
}

export interface Influence {
  confirmed: InfluencePage;
  inferred: InfluencePage;
  contributions: { people: { person: BlendPerson; confirmed: number; inferred: number }[]; others: Others };
}

export interface CompatibilityPoint {
  day: string;
  score: number;
  pairs: number;
  note: string | null;
}

export interface Milestone {
  kind: "plays" | "shared_favorites" | "months" | "years" | "compatibility" | string;
  value: number;
  day: string;
  text: string;
}

export interface BlendEvolution {
  since: string;
  compatibility: {
    points: CompatibilityPoint[];
    yours: { person: BlendPerson; points: { day: string; score: number }[] }[];
    trend: "growing" | "shrinking" | "steady" | null;
    change: number | null;
    since: string | null;
    categories: { id: string; label: string; before: number; after: number }[];
  };
  shared_artists: { id: string; name: string; artwork_url?: string | null; day: string; participants: number; people: BlendPerson[] }[];
  shared_genres: { id: string; name: string; day: string; participants: number; people: BlendPerson[] }[];
  changes: { person: BlendPerson; month: string; artists: { id: string; name: string; before: number; now: number }[]; genres: { id: string; name: string; before: number; now: number }[] }[];
  recommendations: { items: (BlendItem & { liked: number; listeners: number; plays: number })[]; hidden: number };
  milestones: Milestone[];
  note: string;
  reconstruct: { focuses: { id: ReconstructFocus; label: string; description: string }[]; note: string };
}

export interface PlaylistOnDay {
  day: string;
  basis: "snapshot" | "record" | "nearest" | null;
  note: string;
  days_away: number;
  snapshot: { id: string; number: number; kind: string; title: string | null; current_from: ISODateTime | null; current_to: ISODateTime | null } | null;
  items: BlendItem[];
  hidden: number;
}

export type ReconstructFocus = "shared" | "enjoyed" | "together" | "forgotten";

export interface ReconstructedPeriod {
  spec: string;
  kind: string;
  label: string;
  first_day: string;
  last_day: string;
  focus: ReconstructFocus;
  note: string;
}

export interface RecapListItem {
  kind: "month" | "year" | "lifetime";
  period_key: string;
  label: string;
  first_day: string;
  last_day: string;
  finished: boolean;
  generated_at: ISODateTime | null;
  plays: number;
  listened_ms: number;
}

export type BlendRecapCard =
  | { type: "listening_time"; minutes: number; hours: number; previous_minutes: number | null }
  | { type: "variety"; tracks: number; artists: number; albums: number }
  | { type: "top_track"; track: RewindTrackSnap | null; plays: number; runners_up: { track: RewindTrackSnap | null; plays: number }[] }
  | { type: "top_artist"; artist: RewindArtistSnap; plays: number; listeners?: number; runners_up: { artist: RewindArtistSnap; plays: number }[] }
  | { type: "top_genre"; genre: string; share: number; others: { genre: string; share: number }[] }
  | { type: "blend_shared_tracks"; tracks: { track: RewindTrackSnap; plays: number; listeners: number }[] }
  | { type: "blend_discoveries"; tracks: { track: RewindTrackSnap; likes: number; listeners: number; plays: number }[] }
  | { type: "blend_unexpected"; tracks: { track: RewindTrackSnap; likes: number; from: number }[] }
  | { type: "blend_genres_together"; genres: { genre: { id: string; name: string }; plays: number; listeners: number; new: boolean }[] }
  | { type: "blend_compatibility"; before: number; after: number; change: number; first_day: string; last_day: string }
  | { type: "blend_contributions"; people: { person: BlendPerson; tracks?: number; added?: number; introduced?: number }[]; others: Others }
  | { type: "blend_forgotten"; tracks: { track: RewindTrackSnap; people: number; last_on: string }[] };

export interface BlendRecap {
  id: string;
  version: number;
  kind: "month" | "year" | "lifetime";
  period: { key: string; label: string; start: string | null; end: string | null; first_day: string; last_day: string; days: number; tz: string };
  totals: { listening_ms: number; plays: number; tracks: number };
  counted: Counted;
  available: boolean;
  reason: string | null;
  cards: BlendRecapCard[];
  personality: null;
  hidden: number;
  finalized: boolean;
  generated_at: ISODateTime;
  note: string;
}

export interface RecapAnswer {
  recap: BlendRecap | null;
  job: BlendJob | null;
}

/** A past playlist with what you may see of it now (`GET /blends/{id}/snapshots/{s}`). */
export interface SnapshotView {
  snapshot: BlendPlaylistHead | null;
  shares: BlendShares | null;
  items: BlendTrackItem[];
  hidden: number;
  skipped: number;
  warnings: BlendWarning[];
}

export interface SavedSnapshotPlaylist {
  playlist_id: string;
  name: string;
  added: number;
  substituted: number;
  unmatched: number;
  /** References the library doesn't have (their names as the snapshot kept them, null when it had none). */
  skipped: { title: string | null; artist: string | null; reason: string }[];
  hidden: number;
}

// --- keys and calls ----------------------------------------------------------------------------------------------------

export const historyKeys = {
  statistics: (id: UUID, period: string) => [...blendKeys.history(id), "statistics", period] as const,
  influence: (id: UUID) => [...blendKeys.history(id), "influence"] as const,
  influencePage: (id: UUID, certainty: string) => [...blendKeys.history(id), "influence", certainty] as const,
  evolution: (id: UUID) => [...blendKeys.history(id), "evolution"] as const,
  at: (id: UUID, day: string) => [...blendKeys.history(id), "at", day] as const,
  recaps: (id: UUID) => [...blendKeys.history(id), "recaps"] as const,
  recap: (id: UUID, kind: string, period: string) => [...blendKeys.history(id), "recap", kind, period] as const,
  /** Past playlists; under the snapshots root, which a finished reconstruction refreshes (`realtime.ts`). */
  snapshots: (id: UUID, kind: string) => [...blendKeys.snapshots(id), "list", kind] as const,
  snapshot: (id: UUID, snapshotId: UUID) => [...blendKeys.snapshots(id), "one", snapshotId] as const,
  jobs: (id: UUID) => blendKeys.jobs(id),
};

export const historyApi = {
  statistics: (id: UUID, period: string, limit = 20) => api.get<BlendStatistics>(`/blends/${id}/statistics`, { query: { period, limit } }),
  influence: (id: UUID, limit = 20) => api.get<Influence>(`/blends/${id}/influence`, { query: { limit } }),
  influencePage: (id: UUID, certainty: "confirmed" | "inferred", cursor: string | null, limit = 20) =>
    api.get<InfluencePage>(`/blends/${id}/influence`, { query: { certainty, cursor: cursor ?? undefined, limit } }),
  evolution: (id: UUID) => api.get<BlendEvolution>(`/blends/${id}/history`),
  at: (id: UUID, day: string) => api.get<PlaylistOnDay>(`/blends/${id}/history/at`, { query: { day } }),
  reconstruct: (id: UUID, body: { period: string; focus: ReconstructFocus; limit?: number }) => api.post<{ job: BlendJob }>(`/blends/${id}/history/reconstruct`, body),
  recaps: (id: UUID) => api.get<{ items: RecapListItem[] }>(`/blends/${id}/recaps`),
  recap: (id: UUID, kind: string, period: string) => api.get<RecapAnswer>(`/blends/${id}/recaps/${kind}/${encodeURIComponent(period)}`),
  snapshots: (id: UUID, kind: "all" | "generated" | "saved" | "reconstructed", cursor?: string | null, limit = 20) =>
    api.get<{ items: BlendPlaylistHead[]; next_cursor: string | null }>(`/blends/${id}/snapshots`, { query: { kind, cursor: cursor ?? undefined, limit } }),
  snapshot: (id: UUID, snapshotId: UUID) => api.get<SnapshotView>(`/blends/${id}/snapshots/${snapshotId}`),
  keep: (id: UUID, snapshotId: UUID, title?: string) => api.post<BlendPlaylistHead>(`/blends/${id}/snapshots`, { snapshot_id: snapshotId, title: title || undefined }),
  removeSnapshot: (id: UUID, snapshotId: UUID) => api.delete<void>(`/blends/${id}/snapshots/${snapshotId}`),
  savePlaylist: (id: UUID, snapshotId: UUID, name: string) => api.post<SavedSnapshotPlaylist>(`/blends/${id}/snapshots/${snapshotId}/save-playlist`, { name }),
};

// --- words and numbers -------------------------------------------------------------------------------------------------

/** The label every reconstruction carries, also when the server's note is missing. */
export const RECONSTRUCTED_NOTE = "Reconstructed from listening history, not a past playlist";

/** Whose listening a reconstruction has and how much of that time it covers, in counts only: "The listening of 2 of 3
 * participants is in it. Their listening history covers all of that time for 1 person and part of it for 1." */
export function coverageWords(c: ReconstructionCoverage | null | undefined): string | null {
  if (!c || c.of < 1) return null;
  const n = (count: number, one: string, many: string) => `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
  const who =
    c.participants < c.of
      ? `The listening of ${c.participants.toLocaleString("en-US")} of ${n(c.of, "participant", "participants")} is in it.`
      : c.of === 1
        ? "The listening of the only participant is in it."
        : `The listening of all ${n(c.of, "participant", "participants")} is in it.`;
  const parts = ([[c.sufficient, "all of"], [c.partial, "part of"], [c.none, "none of"]] as const).filter(([count]) => count > 0);
  if (parts.length === 0) return who;
  const said = parts.map(([count, how], i) => (i === 0 ? `${how} that time for ${n(count, "person", "people")}` : `${how} it for ${count.toLocaleString("en-US")}`));
  const list = said.length === 1 ? said[0] : `${said.slice(0, -1).join(", ")} and ${said[said.length - 1]}`;
  return `${who} Their listening history covers ${list}.`;
}

/** What a real past playlist says about itself. */
export const ACTUAL_NOTE = "This was the Blend’s playlist then.";

/** The periods the statistics can show: all time, the last days, this month and the years since the Blend began. */
export function statisticsPeriods(createdAt: string, today: Date = new Date()): { value: string; label: string }[] {
  const pad = (n: number) => String(n).padStart(2, "0");
  const thisYear = today.getFullYear();
  const firstYear = Math.min(thisYear, Number(createdAt.slice(0, 4)) || thisYear);
  const options = [
    { value: "all", label: "All time" },
    { value: "7d", label: "The last 7 days" },
    { value: "30d", label: "The last 30 days" },
    { value: "90d", label: "The last 90 days" },
    { value: `${thisYear}-${pad(today.getMonth() + 1)}`, label: "This month" },
  ];
  for (let year = thisYear; year >= firstYear; year--) options.push({ value: String(year), label: year === thisYear ? `This year (${year})` : String(year) });
  return options;
}

/** "2027-01" → "Jan 2027" (axis) and "January 2027" (tables). */
export function monthLabel(key: string, style: "short" | "long" = "short"): string {
  const [y, m] = key.split("-").map(Number);
  if (!y || !m) return key;
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleString("en-US", { month: style, year: "numeric", timeZone: "UTC" });
}

/** A calendar day ("2027-01-31") in words ("Jan 31, 2027"), the same in every time zone. */
export function dayText(day: string | null | undefined, style: "short" | "long" = "short"): string {
  if (!day) return "";
  const [y, m, d] = day.slice(0, 10).split("-").map(Number);
  if (!y || !m || !d) return day;
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-US", { month: style, day: "numeric", year: "numeric", timeZone: "UTC" });
}

/** "YYYY-MM-DD" of a moment: in `timeZone` when given (a Blend's days are those of its own time zone), else in local
 * time (also for a zone this browser doesn't know). */
export function isoDay(date: Date, timeZone?: string): string {
  if (timeZone) {
    try {
      const parts = new Intl.DateTimeFormat("en-US", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(date);
      const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value;
      return `${part("year")}-${part("month")}-${part("day")}`;
    } catch {
      // not a zone this browser knows
    }
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** Quick ways to say when, in the server's grammar (`created`, `ago:6m`), besides Time Machine's own periods. */
export const RECONSTRUCT_PRESETS: { value: string; label: string; description: string }[] = [
  { value: "created", label: "When the Blend was made", description: "30 days before and after the day it was made." },
  { value: "ago:6m", label: "Six months ago", description: "The calendar month six months ago." },
  { value: "ago:1y", label: "A year ago", description: "30 days around this day last year." },
];

/** The words for what happened between two scores ("up 6", "down 3", "the same"). */
export function changeWords(change: number | null): string | null {
  if (change === null) return null;
  if (change === 0) return "the same";
  return change > 0 ? `up ${change}` : `down ${Math.abs(change)}`;
}

export const TREND_WORDS: Record<"growing" | "shrinking" | "steady", string> = {
  growing: "Your music has grown more alike over the last four weeks",
  shrinking: "Your music has grown less alike over the last four weeks",
  steady: "About as alike as four weeks ago",
};

/** A recap's place in the address: `month/2027-01`. */
export function recapPath(blendId: UUID, kind: string, periodKey: string): string {
  return `/blends/${blendId}/history/rewind/${kind}/${encodeURIComponent(periodKey)}`;
}

/** "3 of 4 participants" (or "Everyone" when all are counted). */
export function countedText(counted: Counted): string {
  if (counted.of === 0) return "Nobody is counted yet";
  if (counted.participants === counted.of) return counted.of === 1 ? "The one participant is counted" : `All ${counted.of.toLocaleString("en-US")} participants are counted`;
  return `${counted.participants.toLocaleString("en-US")} of ${counted.of.toLocaleString("en-US")} participants are counted`;
}

/** The newest recap that has been made, for the overview. */
export function newestRecap(items: readonly RecapListItem[]): RecapListItem | null {
  const made = items.filter((r) => r.generated_at && r.kind !== "lifetime");
  made.sort((a, b) => (a.last_day < b.last_day ? 1 : a.last_day > b.last_day ? -1 : a.kind === "month" ? -1 : 1));
  return made[0] ?? items.find((r) => r.generated_at) ?? null;
}

/** Whether a job is still on its way. */
export function jobRunning(job: Pick<BlendJob, "status"> | null | undefined): boolean {
  return Boolean(job && (job.status === "queued" || job.status === "running" || job.status === "waiting"));
}
