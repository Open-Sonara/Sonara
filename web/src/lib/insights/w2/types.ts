/**
 * Sonara Insights (Phase 43), W2: the shapes of the pages about what is played (rankings, one artist, album or track), taste,
 * discovery, recommendations and achievements (docs/API.md, "Insights"; `schemas/insights_{listening,taste,sharing}.py`).
 * Everywhere: null is "not known" or "too little to say it", never 0. Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";
import type { Basis, CompareTo, Coverage, FilterNode, Grain, InsightsResult, ItemsRequest, Period, ResultKey, ResultValue, ResultWarning, Span } from "../types";

// --- asking -----------------------------------------------------------------------------------------------------------

/** What every page here can be asked with. The pages about taste and discovery take no filter. */
export interface PageAsk {
  period: Period | null;
  /** null: compare with nothing. */
  compare?: CompareTo | null;
  filter?: FilterNode | null;
}

/** Plays count the same, or longer songs count more. */
export type Weight = "plays" | "time";

// --- what the pages about listening have in common ---------------------------------------------------------------------

export interface ListeningPage {
  period: Span;
  comparison: InsightsResult["comparison"];
  filters: FilterNode | null;
  /** Names of what the filters name, by id. */
  labels: Record<string, string>;
  warnings: ResultWarning[];
  computed_at: string;
  calculation_version: number;
  cached: boolean;
}

/** One number that explains itself. */
export interface Figure extends ResultValue {
  key: string;
  label: string;
  unit: string;
  basis: Basis;
  definition: string | null;
  about: ResultKey | null;
  previous_about: ResultKey | null;
  entity: string | null;
  coverage: Coverage | null;
  /** Why it isn't known, or what to know about it. */
  note: string | null;
  /** `POST /insights/query` answers it with what is behind the number. */
  question: Record<string, unknown> | null;
}

export interface Choice {
  id: string;
  label: string;
}

/** A recording as the library calls it today, else as it was called when it was played. */
export interface RecordingName {
  /** What `GET /insights/tracks/{key}` takes, also for what isn't in the library. */
  key: string;
  track_id: UUID | null;
  title: string;
  artist: string | null;
  image: string | null;
}

export interface Moment {
  day: string;
  at: string;
  /** "day": only the day is known. */
  time_precision: string;
  days_ago: number;
  recording: RecordingName;
}

/** The quarter with the most plays. */
export interface Peak {
  label: string;
  from: string;
  to: string;
  plays: number;
  listened_ms: number;
  period: Period;
}

export interface Streak {
  days: number;
  from: string;
  to: string;
  current: number;
  active_days: number;
}

// --- rankings -----------------------------------------------------------------------------------------------------------

export interface RankingOrder extends Choice {
  unit: string | null;
  definition: string | null;
}

export interface Ranking extends ListeningPage {
  kind: string;
  label: string;
  order: string;
  kinds: Choice[];
  orders: RankingOrder[];
  answer: InsightsResult;
  next_offset: number | null;
  request: ItemsRequest;
}

// --- one artist, album, track ----------------------------------------------------------------------------------------------

export type HeardState = "full" | "partly" | "unknown" | "untouched";

/** How much of an album in the library was ever heard to the end. */
export interface AlbumHeard {
  tracks: number;
  tracks_played: number;
  tracks_heard: number;
  tracks_not_known: number;
  share_heard: number | null;
  state: HeardState;
  plays: number;
}

export interface HeardAlbum extends AlbumHeard, ResultKey {}

export interface ArtistLibrary {
  tracks: number;
  tracks_played: number;
  tracks_heard: number;
  albums: number;
  albums_heard: number;
  albums_started: number;
  albums_untouched: number;
  albums_list: HeardAlbum[] | null;
}

export interface FoundAfter extends ResultKey {
  plays: number;
  first_day: string;
  reasons: ("same_genres" | "same_recordings")[];
}

export interface ArtistNumbers {
  artist: ResultKey;
  figures: Figure[];
  first_listen: Moment | null;
  last_listen: Moment | null;
  peak: Peak | null;
  streak: Streak | null;
  plays_ever: number;
  activity: InsightsResult;
  library: ArtistLibrary;
}

export interface ArtistPage extends ArtistNumbers, ListeningPage {
  tracks: InsightsResult;
  albums: InsightsResult;
  found_after: FoundAfter[];
  steps: Grain;
  request: ItemsRequest;
}

export interface ArtistsCompared extends ListeningPage {
  items: ArtistNumbers[];
  tracks_together: number;
  steps: Grain;
}

export interface AlbumTrack extends RecordingName {
  disc: number;
  number: number | null;
  duration_ms: number | null;
  plays: number;
  starts: number;
  listened_ms: number;
  completed: number;
  skips: number;
  completion_rate: number | null;
  skip_rate: number | null;
  /** To the end, ever; null: no play says how it ended. */
  heard: boolean | null;
  filed_elsewhere: boolean;
}

export interface AlbumInOrder {
  runs: number;
  least: number;
  full: number;
  last_full: string | null;
  longest: { tracks: number; day: string } | null;
  untimed_plays: number;
}

export interface AlbumMissingTrack {
  disc: number | null;
  number: number | null;
  title: string | null;
  duration_ms: number | null;
  bonus: boolean;
  unverified: boolean;
}

export interface AlbumPage extends ListeningPage {
  album: ResultKey;
  figures: Figure[];
  heard: AlbumHeard;
  tracks: AlbumTrack[];
  first_listen: Moment | null;
  last_listen: Moment | null;
  peak: Peak | null;
  in_order: AlbumInOrder;
  activity: InsightsResult;
  /** Ids of tracks, at most five each. */
  most_skipped: string[];
  most_repeated: string[];
  unplayed: string[];
  unfinished: string[];
  missing: { expected: number | null; owned: number; provisional: boolean; tracks: AlbumMissingTrack[] };
  editions: HeardAlbum[];
  steps: Grain;
  requests: { played: ItemsRequest; unplayed: ItemsRequest; skipped: ItemsRequest };
}

export interface UnfinishedAlbums extends ListeningPage {
  order: string;
  orders: Choice[];
  items: (HeardAlbum & { unfinished: string[] })[];
  total: number;
  next_offset: number | null;
  heard_in_full: number;
  not_known: number;
}

export type TrackEventKind =
  | "added"
  | "first_listen"
  | "first_completed"
  | "liked"
  | "unliked"
  | "rated"
  | "unrated"
  | "playlist_added"
  | "playlist_removed"
  | "hidden"
  | "unhidden"
  | "peak"
  | "on_repeat"
  | "came_back"
  | "less_often"
  | "version_switch";

export interface TrackEvent {
  kind: TrackEventKind;
  label: string;
  day: string;
  /** The last day of something that went on. */
  to: string | null;
  at: string | null;
  /** False: the day is the one it was imported on. */
  date_known: boolean;
  imported: boolean;
  plays: number | null;
  days: number | null;
  old: number | null;
  new: number | null;
  playlist: ResultKey | null;
  versions: { from: RecordingName; to: RecordingName } | null;
}

export interface TrackVersion extends RecordingName {
  types: Choice[];
  this: boolean;
  plays: number;
  listened_ms: number;
  plays_ever: number;
  first_day: string | null;
  last_day: string | null;
}

export interface TrackPage extends ListeningPage {
  track: RecordingName & { album: ResultKey | null; artists: ResultKey[]; duration_ms: number | null; in_library: boolean; added_at: string | null };
  figures: Figure[];
  first_listen: Moment | null;
  last_listen: Moment | null;
  peak: Peak | null;
  streak: Streak | null;
  plays_ever: number;
  best_day: { day: string; plays: number } | null;
  /** `less`: fewer than half as many as before; null: it can't be told. */
  lately: { days: number; from: string; plays: number; before: number; less: boolean | null };
  activity: InsightsResult;
  steps: Grain;
  timeline: TrackEvent[];
  changes_since: string | null;
  versions: TrackVersion[];
  request: ItemsRequest;
}

export interface UnplayedFavorite extends RecordingName {
  plays: number;
  listened_ms: number;
  last_day: string | null;
  days_ago: number | null;
  liked: boolean;
  liked_at: string | null;
  rating: number | null;
}

export interface UnplayedFavorites extends ListeningPage {
  days: number;
  order: string;
  orders: Choice[];
  items: UnplayedFavorite[];
  total: number;
  never_played: number;
  favorites: number;
  next_offset: number | null;
  track_ids: string[];
  uncertain: { reason: string; message: string } | null;
}

// --- taste ----------------------------------------------------------------------------------------------------------------------

/** What `POST /insights/items` and `/insights/query` take to show what is behind a number, with the page's own period. */
export interface Drill {
  dataset: string;
  filters: FilterNode | null;
}

/** A value and what it was in the earlier period (`percent` null for rates: their change is in points). */
export interface Compared {
  value: number | null;
  previous: number | null;
  change: number | null;
  percent: number | null;
  new: boolean;
}

export interface TastePage {
  period: Span;
  comparison: InsightsResult["comparison"];
  /** The period as Time Machine's pages write it; null: Time Machine is off. */
  time_machine: string | null;
  coverage: Coverage[];
  warnings: ResultWarning[];
  basis: Basis;
  computed_at: string;
  calculation_version: number;
  cached: boolean;
}

/** One step of a graph; without enough data its values are null. */
export interface Step {
  id: string;
  label: string;
  from: string;
  to: string;
  plays: number;
  enough_data: boolean;
}

export interface Line {
  id: string;
  name: string;
  values: (number | null)[];
}

export interface NotMeasured {
  key: string;
  label: string;
  reason: string;
}

export interface Evidence {
  key: string;
  id: string | null;
  label: string;
  value: number | string | null;
  unit: string;
  drill: Drill | null;
}

export interface Trait {
  key: string;
  label: string;
  unit: string;
  definition: string;
  basis: Basis;
  value: number | null;
  sentence: string;
  evidence: Evidence[];
  enough_data: boolean;
  coverage: Coverage;
  drill: Drill | null;
}

export interface TasteProfile extends TastePage {
  since: string | null;
  from_day: string;
  plays: number;
  recordings: number;
  listened_ms: number;
  traits: Trait[];
  not_measured: NotMeasured[];
  note: string;
}

/** Whether a change shows in two of the last three months, or may be temporary. */
export type Holds = "lasting" | "recent";

export interface JudgedMonth {
  id: string;
  label: string;
  value: number | null;
  plays: number;
  holds: boolean;
}

export interface Shift {
  id: string;
  name: string | null;
  now: number;
  then: number;
  change: number;
  plays: number;
  direction: "up" | "down";
  sentence: string;
  holds: Holds;
  holds_because: string;
  months: JudgedMonth[];
  drill: Drill;
}

export interface SoundShift {
  id: string;
  name: string;
  unit: string;
  now: number | null;
  then: number | null;
  known_plays: number;
  plays: number;
  enough_data: boolean;
  direction: "up" | "down" | null;
  sentence: string | null;
  holds: Holds | null;
  holds_because: string | null;
  months: JudgedMonth[];
}

export interface TasteEvolution extends TastePage {
  plays: Compared;
  artists: { emerging: Shift[]; declining: Shift[] };
  shifts: { genres: Shift[]; subgenres: Shift[]; decades: Shift[]; languages: Shift[]; version_types: Shift[] };
  new_subgenres: { id: string; name: string | null; plays: number; first_day: string; sentence: string; drill: Drill }[];
  sound: SoundShift[];
  discovery: {
    now: number | null;
    then: number | null;
    direction: "up" | "down" | null;
    sentence: string | null;
    holds: Holds | null;
    holds_because: string | null;
    months: JudgedMonth[];
    drill: Drill;
  } | null;
  rediscovered: {
    id: string;
    name: string | null;
    plays: number;
    plays_before: number;
    months_without: number;
    last_month: string;
    back_on: string;
    sentence: string;
    drill: Drill;
  }[];
  over_time: { grain: Grain; steps: Step[]; dimensions: { id: string; name: string; series: Line[] }[]; sound: Line[]; new_share: (number | null)[] };
  eras: { id: string; spec: string; title: string; from: string; to: string }[];
  lasting_needs: { months: number; of: number; plays: number; days: number };
  note: string;
}

export interface TopValue {
  id: string;
  name: string | null;
  share: number;
  plays: number;
  listened_ms: number;
  drill: Drill;
}

export interface TasteDiversity extends TastePage {
  weight: Weight;
  unique: Record<"tracks" | "artists" | "albums" | "genres" | "subgenres", Compared>;
  dimensions: { id: "artists" | "genres"; enough_data: boolean; effective: Compared; sentence: string | null; top_share: Compared; top: TopValue[] }[];
  listening_time: { enough_data: boolean; songs: number; parts: { songs: number; count: number | null; share: number | null }[] };
  repetition: { replay_rate: Compared; plays_per_track: Compared; played_once: { tracks: number; share: number | null } };
  new_music: {
    enough_data: boolean;
    new_tracks: number;
    new_artists: number;
    days_with_new: number;
    share_of_songs: number | null;
    share_of_plays: number | null;
    new_artists_share: number | null;
    drill: Drill;
  };
  /** null while it isn't turned on. */
  score: { value: Compared; enough_data: boolean; sentence: string | null; note: string; over_time: (number | null)[] } | null;
  over_time: { grain: Grain; steps: Step[]; effective_artists: (number | null)[]; effective_genres: (number | null)[] };
  note: string;
}

export interface SoundFeature {
  id: string;
  name: string;
  unit: string;
  enough_data: boolean;
  known_plays: number;
  plays: number;
  average: Compared;
  quarter: number | null;
  median: number | null;
  three_quarters: number | null;
  buckets: { id: string; label: string; low: number; high: number; plays: number; listened_ms: number; share: number | null; drill: Drill | null }[];
}

export interface SoundTags {
  enough_data: boolean;
  known_plays: number;
  plays: number;
  items: { id: string; name: string | null; plays: number; listened_ms: number; share: number | null; drill: Drill }[];
}

export interface SoundTrack {
  track_id: UUID;
  title: string;
  artist: string | null;
  image: string | null;
  plays: number;
  listened_ms: number;
  bpm: number | null;
  energy: number | null;
  danceability: number | null;
  loudness: number | null;
  key: string | null;
}

export interface TasteSound extends TastePage {
  weight: Weight;
  features: SoundFeature[];
  keys: { enough_data: boolean; known_plays: number; plays: number; minor_share: number | null; items: { id: string; plays: number; listened_ms: number; share: number | null; drill: Drill }[] };
  moods: SoundTags;
  activities: SoundTags;
  over_time: { grain: Grain; steps: Step[]; features: Line[] };
  combination: {
    asked: Record<string, number | string>;
    tracks: number;
    plays: number;
    listened_ms: number;
    share: number | null;
    unknown: { tracks: number; plays: number };
    items: SoundTrack[];
    drill: Drill;
  } | null;
  energy_levels: { id: "low" | "medium" | "high"; from: number; to: number }[];
  not_measured: NotMeasured[];
  note: string;
}

/** What a combination can be asked with (`GET /insights/taste/audio`). */
export interface SoundAsk {
  bpm_min?: number;
  bpm_max?: number;
  energy_level?: "low" | "medium" | "high";
  danceability_min?: number;
  loudness_min?: number;
  loudness_max?: number;
  key?: string;
  mood?: string;
}

export interface PlayedVersion {
  track_id: UUID;
  title: string | null;
  artist: string | null;
  image: string | null;
  types: string[];
  plays: number;
  listened_ms: number;
}

export interface TasteVersions extends TastePage {
  weight: Weight;
  types: { id: string; name: string; plays: number; listened_ms: number; recordings: number; suggested_plays: number; share: Compared; drill: Drill }[];
  covers: { plays: number; listened_ms: number; share_of_time: number | null; enough_data: boolean; sentence: string | null; drill: Drill };
  editions: { explicit_plays: number; clean_plays: number; unknown_plays: number; explicit_share: number | null; drill: Drill };
  works: {
    total: number;
    items: {
      work_id: string;
      title: string | null;
      plays: number;
      listened_ms: number;
      recordings: number;
      versions: PlayedVersion[];
      most_played: string | null;
      sentence: string | null;
      drill: Drill;
    }[];
  };
  covers_over_originals: { work_id: string; title: string | null; cover: PlayedVersion; original: PlayedVersion; sentence: string }[];
  remixers: { id: string; name: string | null; artist_id: string | null; plays: number; listened_ms: number; recordings: number; drill: Drill }[];
  nightcore: { plays: number; share: number | null; direction: "up" | "down" | "steady" | null; sentence: string | null; values: (number | null)[]; enough_data: boolean; drill: Drill };
  missing_originals: { total: number; items: (PlayedVersion & { original_title: string | null; original_artist: string | null; status: string })[]; actions: string[]; drill: Drill | null };
  over_time: { grain: Grain; steps: Step[]; series: Line[] };
}

// --- Time Machine -----------------------------------------------------------------------------------------------------------------

export interface TimeMachineLinks {
  period: Span;
  spec: string;
  available: boolean;
  reason: "server_off" | "off" | null;
  basis: { state: string; recorded_plays: number; imported_plays: number; day_only_plays: number; covered_days: number; days: number; warnings: Record<string, unknown>[] } | null;
  /** Soundtracks this period can become; `config` goes to `POST /timemachine/mixes/generate`. */
  experiences: { key: string; label: string; period: string; spec: string; config: Record<string, unknown> }[];
}

// --- discovery and recommendations ---------------------------------------------------------------------------------------------------

export interface DiscoverySource {
  id: string | null;
  label: string;
  new_tracks: number;
  share: number | null;
  played_again: number;
  liked: number;
  played_again_rate: number | null;
  enough_data: boolean;
  drill: Drill;
}

export interface DiscoveryPart {
  tracks: number;
  rate: number | null;
}

export interface DiscoveryWait {
  median_days: number | null;
  tracks: number;
  enough_data: boolean;
}

export interface DiscoveryCount {
  tracks: number | null;
  drill: Drill;
}

export interface Discovery extends TastePage {
  totals: Record<"new_tracks" | "new_artists" | "new_albums" | "new_share" | "days_with_new", Compared> & { plays: number; recordings: number };
  released: { new: DiscoveryCount; older: DiscoveryCount; unknown: number; new_share: number | null };
  over_time: { grain: Grain; items: { id: string; label: string; new_tracks: number; new_artists: number; new_albums: number; drill: Drill }[] };
  sources: DiscoverySource[];
  best_sources: { enough_data: boolean; needs: number; items: { id: string; label: string; new_tracks: number; played_again: number; played_again_rate: number }[] };
  after: { discovered: number; within_days: number; enough_data: boolean; played_again: DiscoveryPart; liked: DiscoveryPart; added_to_playlists: DiscoveryPart };
  time_to_first_play: { since_added: DiscoveryWait; since_recommended: DiscoveryWait };
  newest: { track_id: UUID; title: string; artist: string | null; image: string | null; day: string; source: string | null; source_label: string | null; new_music: boolean | null }[];
}

/** One algorithm, place or service. `has_list` false: its songs go straight into the queue, so nothing is ever "shown". */
export interface RecommendationsGroup {
  id: string;
  label: string;
  offered: number;
  shown: number | null;
  selected: number;
  not_chosen: number | null;
  played: number;
  completed: number;
  skipped: number;
  first_listens: number;
  repeated: number;
  liked: number;
  hidden: number;
  added: number;
  acquired: number;
  chosen_rate: number | null;
  completed_rate: number | null;
  liked_rate: number | null;
  versions: number[];
  /** How many recordings the rates rest on. */
  sample: number;
  enough_data: boolean;
  has_list: boolean;
  drill: Drill;
}

export interface Recommendations extends TastePage {
  recording: { on: boolean; server: boolean; learning: boolean; since: string | null; kept_days: number };
  totals: Record<string, Compared>;
  needs: number;
  within_days: number;
  algorithms: RecommendationsGroup[];
  places: RecommendationsGroup[];
  providers: RecommendationsGroup[];
  unsuccessful: DiscoveryCount;
  older_are_sums: boolean;
}

// --- achievements -----------------------------------------------------------------------------------------------------------------------

export interface Achievement {
  id: UUID;
  key: string;
  family: string;
  title: string;
  detail: string;
  reached_on: string;
  value: number | null;
  /** "history": older plays reached it, which Sonara counted later. */
  basis: "native" | "history" | (string & {});
  seen: boolean;
  subject: { kind: "album" | "artist" | "genre" | "track"; id: string; label: string; image: string | null } | null;
  /** Others may see it, if the person shares achievements. */
  outside: boolean;
  drill: ItemsRequest | null;
}

export interface Achievements {
  enabled: boolean;
  /** False: they weren't counted yet. */
  ready: boolean;
  items: Achievement[];
  unseen: number;
  families: { key: string; label: string; description: string; count: number }[];
  note: string;
  next_cursor: string | null;
}
