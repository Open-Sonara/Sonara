/**
 * Sonara Insights (Phase 43), W1: the shapes of the pages about listening (docs/API.md, "Listening"; server
 * `schemas/insights_listening.py`): overview, rankings, heatmaps, history, sessions, and what the sections of two periods
 * side by side hold. Not desktop-synced; no `next/*` imports.
 */
import type { ApiTrack, ISODateTime, UUID } from "@/lib/api/types";
import type { Basis, Choice, Coverage, FilterNode, Grain, InsightsQuery, InsightsResult, ItemsRequest, ResultKey, ResultRow, ResultValue, ResultWarning, Span, Unit } from "../types";

/** One number that explains itself. `value` null: not known (`note` says why), never 0. */
export interface ListeningFigure extends ResultValue {
  key: string;
  label: string;
  unit: Unit;
  basis: Basis;
  definition: string | null;
  /** Who or what it's about: the favorite artist, the most active day, the longest session. */
  about: ResultKey | null;
  previous_about: ResultKey | null;
  /** What kind of thing `about` is. */
  entity: string | null;
  coverage: Coverage | null;
  note: string | null;
  /** For `POST /insights/query`: what is behind the number. */
  question: InsightsQuery | null;
}

/** What every page about listening has. */
export interface ListeningPage {
  period: Span;
  comparison: InsightsResult["comparison"];
  filters: FilterNode | null;
  labels: Record<string, string>;
  warnings: ResultWarning[];
  computed_at: ISODateTime;
  calculation_version: number;
  cached: boolean;
}

export interface OverviewAnswer extends ListeningPage {
  figures: ListeningFigure[];
  /** The steps a chart of this period is readable in. */
  steps: Grain;
}

export interface RankingAnswer extends ListeningPage {
  kind: string;
  label: string;
  order: string;
  kinds: Choice[];
  orders: (Choice & { unit: Unit | null; definition: string | null })[];
  answer: InsightsResult;
  next_offset: number | null;
  request: ItemsRequest | null;
}

export interface HeatmapAnswer extends ListeningPage {
  kind: string;
  label: string;
  kinds: Choice[];
  metric: string;
  metrics: (Choice & { unit: Unit | null; definition: string | null })[];
  answer: InsightsResult;
  busiest: ResultRow[];
  /** How many days of the period have each weekday or month: a cell without a row is 0 where there were such days. */
  days: { keys: Record<string, string>; days: number }[];
  request: ItemsRequest | null;
}

export type Outcome = "completed" | "partial" | "skipped" | "continued";

export interface Named {
  id: string | null;
  label: string;
}

/** A recording as the library calls it today, else as it was called when it was played. */
export interface RecordingName {
  key: string;
  /** null: it isn't in the library. */
  track_id: UUID | null;
  title: string;
  artist: string | null;
  image: string | null;
}

export interface PlayedRecording extends RecordingName {
  id: UUID;
  started_at: ISODateTime;
  /** In the person's time zone. */
  day: string;
  /** `day`: the time isn't known. */
  time_precision: "second" | "minute" | "day" | (string & {});
  album: string | null;
  duration_ms: number | null;
  played_ms: number | null;
  wall_ms: number | null;
  heard_ms: number | null;
  /** Whether it counts as a play. */
  counted: boolean;
  outcome: Outcome | null;
  /** `id` null: the list it was played from is gone (or was never named). */
  context: { type: string; id: string | null; label: string | null } | null;
  /** Codes: what they are called is in the dataset (`codeLabel`). */
  source_kind: string | null;
  quality: string | null;
  network: string | null;
  client: ResultKey | null;
  imported_from: Named | null;
}

export interface HistoryAnswer extends ListeningPage {
  items: PlayedRecording[];
  /** Only with the first page, and not for a text. */
  totals: { starts: number; plays: number; listened_ms: number } | null;
  next_cursor: string | null;
  /** Older plays of the period were summarized: the list begins on this day, the totals count them. */
  kept_since: string | null;
  /** The tracks of these plays that are in the library, to play. */
  tracks: Record<string, ApiTrack>;
  request: ItemsRequest | null;
}

/** Which plays to delete (`docs/API.md`, "Insights: your data"); kinds narrow each other. */
export interface HistorySelection {
  recordings?: string[];
  since?: ISODateTime;
  /** Not part of it any more. */
  until?: ISODateTime;
  first_day?: string;
  last_day?: string;
}

/** What deleting them takes, or would take (`preview`). */
export interface HistoryDeletion {
  preview: boolean;
  /** Every started play; the number to confirm. */
  events: number;
  plays: number;
  listened_ms: number;
  /** What was made from them and goes too, or is made again. */
  also: { code: string; count: number; text: string }[];
  /** What doesn't go, and why. */
  stays: { code: string; count: number | null; text: string }[];
  /** What recovery points still hold. */
  backups: string;
  /** Files that were downloaded or sent before can't be reached. */
  downloaded_files: string;
}

export interface SessionName extends ResultKey {
  plays: number;
}

export interface ListeningSession {
  id: UUID;
  day: string;
  started_at: ISODateTime;
  ended_at: ISODateTime;
  length_ms: number;
  listened_ms: number;
  starts: number;
  plays: number;
  completed: number;
  skips: number;
  completion_rate: number | null;
  tracks: number;
  client: ResultKey | null;
  imported_from: Named | null;
  /** The length is at least this. */
  approximate: boolean;
  truncated: boolean;
  gap_min: number;
  artists: SessionName[];
  genres: SessionName[];
  /** Null where the session is only kept as sums. */
  different_artists: number | null;
  different_genres: number | null;
  /** Its single plays aren't kept: it can't be opened. */
  summarized: boolean;
}

export type SessionOrder = "newest" | "longest" | "most_music" | "most_plays";

export interface SessionsAnswer extends ListeningPage {
  order: SessionOrder;
  orders: Choice[];
  items: ListeningSession[];
  totals: { sessions: number; average_length_ms: number | null; longest_ms: number | null; length_ms: number; plays: number; listened_ms: number } | null;
  next_cursor: string | null;
  /** Days whose sessions aren't put together yet. */
  missing_days: number;
}

export interface SplitValue extends ResultKey {
  plays: number;
  listened_ms: number;
  /** 0 to 100, of `part_of`. */
  share: number;
}

export interface Split {
  values: SplitValue[];
  different: number;
  part_of: number;
  coverage: Coverage;
}

export interface SessionParts {
  session: ListeningSession;
  breakdowns: Record<string, Split>;
  energy: {
    points: { started_at: ISODateTime; track_id: UUID | null; energy: number | null }[];
    mean: number | null;
    change: number | null;
    trend: "rising" | "falling" | "steady" | null;
    coverage: Coverage;
  };
  repeated: (RecordingName & { plays: number; listened_ms: number })[];
  outcomes: { pattern: (Outcome | null)[]; completed: number; partial: number; skipped: number; continued: number; unknown: number };
  /** Plays that can't be shown to the account. */
  hidden: number;
}

export interface SessionAnswer extends SessionParts {
  plays: PlayedRecording[];
  track_ids: UUID[];
  tracks: Record<string, ApiTrack>;
  computed_at: ISODateTime;
  calculation_version: number;
}

export interface SharedNames {
  total: number;
  items: (ResultKey | RecordingName)[];
}

export interface SessionComparison {
  items: SessionParts[];
  common: { tracks: SharedNames; artists: SharedNames; genres: SharedNames };
  computed_at: ISODateTime;
  calculation_version: number;
}

// --- of the pages about taste and discovery, what the overview shows too -----------------------------------------------------

/** `GET /insights/discovery`: the artists played for the first time. */
export interface NewArtists extends Pick<ListeningPage, "period" | "comparison" | "warnings"> {
  totals: { new_artists: ResultValue };
  newest_artists: { id: UUID; name: string; image: string | null; day: string }[];
}

/** `GET /insights/taste/diversity`. */
export interface Diversity {
  dimensions: { id: string; enough_data: boolean; effective: ResultValue; sentence: string | null }[];
}

/** `GET /insights/taste/versions`: songs that were played in several recordings. */
export interface SongVersions {
  works: {
    total: number;
    items: { work_id: UUID; title: string; plays: number; recordings: number; versions: { track_id: UUID | null; title: string; artist: string | null; plays: number }[]; sentence: string | null; drill: { dataset: string; filters: FilterNode } | null }[];
  };
}

// --- what the sections of `POST /insights/compare` hold --------------------------------------------------------------------

export interface NameChange extends ResultKey {
  plays: number;
  previous_plays: number;
}

export interface NameList {
  total: number;
  items: NameChange[];
}

export interface ArtistsSection {
  top: InsightsResult;
  stayed: number;
  /** null: nothing is known from before, so what is new can't be told. */
  new: NameList | null;
  returning: NameList | null;
  gone: NameList;
}

export interface TracksSection {
  top: InsightsResult;
  different: ResultValue;
  new: { value: number | null; previous: number | null };
  discovery_rate: ResultValue;
}

export interface Shift extends ResultKey {
  /** Percent of the plays, now and then; `change` in points. */
  value: number | null;
  previous: number | null;
  change: number | null;
  plays: number;
  previous_plays: number;
}

export interface ShiftsSection {
  top?: InsightsResult;
  shifts: { part_of: { value: number; previous: number }; items: Shift[] };
  /** Versions: another recording of the same work is played now. */
  switched?: { work: ResultKey; now: RecordingName & { plays: number }; before: RecordingName & { plays: number } }[];
}

export interface SoundSection {
  figures: ListeningFigure[];
}

export interface SessionsSection {
  totals: InsightsResult;
  by_length: InsightsResult;
}

export interface LibrarySection {
  growth: InsightsResult;
}
