/**
 * Sonara Migration (Phase 38), ML: the client and pure helpers behind the library data parts (`parts/library.tsx`):
 * the CSV/TSV column mapping preview of a playlist-file source (`GET /migration/sources/{id}/columns`, corrections
 * saved in the source's `settings.csv_columns`), the options of the playlists, smart playlists, favorites and ratings
 * categories as the server reads them (`services/migrate/playlists.py` `options_of`, `smart.py` `smart_options`,
 * `personal.py`), the playlist conflict mode (the plan's `playlist_conflict` unless a category sets its own), and the
 * smart playlist compatibility table of a preview (`categories.smart_playlists.details.compatibility`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "./api";
import type { CategoryChoice, MigrationCategory, PlanInput, PlanView, PlaylistConflict, PreviewDocument, SourceView } from "./types";

const enc = encodeURIComponent;

// --- CSV column mapping ---------------------------------------------------------------------------------------------

/** The columns Sonara reads from a CSV/TSV playlist export (server `adapters/files.py` `CSV_COLUMNS`). */
export const CSV_COLUMNS = ["title", "artist", "album", "album_artist", "duration", "isrc", "spotify_uri", "musicbrainz_recording_id", "added_at", "playlist", "path", "year", "genre", "track_number"] as const;
export type CsvColumn = (typeof CSV_COLUMNS)[number];

export const CSV_COLUMN_LABELS: Record<CsvColumn, string> = {
  title: "Title",
  artist: "Artist",
  album: "Album",
  album_artist: "Album artist",
  duration: "Duration",
  isrc: "ISRC",
  spotify_uri: "Spotify link or URI",
  musicbrainz_recording_id: "MusicBrainz recording ID",
  added_at: "Date added",
  playlist: "Playlist name",
  path: "File path",
  year: "Year",
  genre: "Genre",
  track_number: "Track number",
};

/** One CSV/TSV upload's mapping as the server reads it (after the source's corrections). */
export interface CsvFileColumns {
  upload_id: UUID | null;
  name: string;
  delimiter: string;
  headers: string[];
  /** The export the headers were recognized as (Exportify, TuneMyMusic, Soundiiz…), if any. */
  preset: { key: string; label: string } | null;
  columns: Partial<Record<CsvColumn, string>>;
  unused: string[];
  known_columns: string[];
  missing_title: boolean;
  /** The first rows as the mapping reads them. */
  sample: Partial<Record<CsvColumn, string>>[];
}

/** An upload the server couldn't read as a table. */
export interface CsvFileError {
  upload_id: UUID | null;
  name: string;
  error: string;
}

export type CsvFile = CsvFileColumns | CsvFileError;

export function isCsvError(file: CsvFile): file is CsvFileError {
  return "error" in file;
}

/** A column → header choice per known column (null: not read from this file). */
export type CsvMapping = Record<CsvColumn, string | null>;

/** The full mapping of a file (every known column, mapped or not), as the editor starts from it. */
export function mappingOf(file: CsvFileColumns): CsvMapping {
  const out = {} as CsvMapping;
  for (const column of CSV_COLUMNS) {
    const header = file.columns[column];
    out[column] = header && file.headers.includes(header) ? header : null;
  }
  return out;
}

/** Headers chosen for more than one column (the editor warns: one header can feed only one column). */
export function duplicateHeaders(mapping: CsvMapping): string[] {
  const seen = new Map<string, number>();
  for (const header of Object.values(mapping)) if (header) seen.set(header, (seen.get(header) ?? 0) + 1);
  return [...seen].filter(([, n]) => n > 1).map(([h]) => h);
}

/**
 * The source's settings with one upload's corrected mapping (`settings.csv_columns[upload id]`). `PATCH
 * /migration/sources/{id}` replaces the settings, so everything else in them is kept as it is.
 */
export function settingsWithMapping(source: Pick<SourceView, "settings">, uploadId: UUID, mapping: CsvMapping): Record<string, unknown> {
  const settings = { ...(source.settings ?? {}) };
  const current = settings.csv_columns;
  const all = current && typeof current === "object" && !Array.isArray(current) ? { ...(current as Record<string, unknown>) } : {};
  all[uploadId] = { ...mapping };
  settings.csv_columns = all;
  return settings;
}

export const libraryKeys = {
  /** Under the source's key: refreshing the source refreshes its column previews too. */
  columns: (sourceId: UUID) => [...migrationKeys.source(sourceId), "columns"] as const,
};

export const libraryApi = {
  /** The column mapping preview of a playlist-file source's CSV/TSV uploads (other sources: no files). */
  columns: (sourceId: UUID) => api.get<{ files: CsvFile[] }>(`/migration/sources/${enc(sourceId)}/columns`),
};

// --- category options -----------------------------------------------------------------------------------------------

function bool(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

export interface PlaylistOptions {
  /** `private` (default) or `keep` the source's visibility (public → everyone signed in, shared → shared). */
  visibility: "private" | "keep";
  folders: boolean;
  artwork: boolean;
  review_unmatched: boolean;
}

/** The playlists category's options with the server's defaults. */
export function playlistOptions(value: Record<string, unknown> | undefined): PlaylistOptions {
  const v = value ?? {};
  return {
    visibility: v.visibility === "keep" ? "keep" : "private",
    folders: bool(v.folders, true),
    artwork: bool(v.artwork, true),
    review_unmatched: bool(v.review_unmatched, true),
  };
}

export const UNTRANSLATABLE_MODES = ["keep", "exclude", "snapshot"] as const;
export type UntranslatableMode = (typeof UNTRANSLATABLE_MODES)[number];

export const UNTRANSLATABLE_LABELS: Record<UntranslatableMode, { label: string; description: string }> = {
  keep: { label: "Ask me in the review queue", description: "Nothing is created for a smart playlist with rules Sonara can’t express until you decide." },
  exclude: { label: "Create it without those rules", description: "Created at once with the rules that translate; the description says rules were left out and the originals are kept." },
  snapshot: { label: "Import its current tracks instead", description: "Where the source lists them, the tracks become a regular playlist labelled as a snapshot." },
};

function isMode(value: unknown): value is UntranslatableMode {
  return typeof value === "string" && (UNTRANSLATABLE_MODES as readonly string[]).includes(value);
}

export interface SmartOptions {
  untranslatable: UntranslatableMode;
  visibility: "private" | "keep";
  /** Per source playlist (its source id): a choice that overrides `untranslatable`. */
  per_playlist: Record<string, UntranslatableMode>;
}

export function smartOptions(value: Record<string, unknown> | undefined): SmartOptions {
  const v = value ?? {};
  const per: Record<string, UntranslatableMode> = {};
  if (v.per_playlist && typeof v.per_playlist === "object" && !Array.isArray(v.per_playlist)) {
    for (const [key, mode] of Object.entries(v.per_playlist as Record<string, unknown>)) if (isMode(mode)) per[key] = mode;
  }
  return { untranslatable: isMode(v.untranslatable) ? v.untranslatable : "keep", visibility: v.visibility === "keep" ? "keep" : "private", per_playlist: per };
}

/** The ratings category's "favorite tracks rated at least N stars" (null: off, the default). */
export function favoriteThreshold(value: Record<string, unknown> | undefined): number | null {
  const n = value?.favorite_from_rating_at_least;
  return typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 5 ? n : null;
}

/** Options with one key set, or removed when `next` is undefined (the server then uses its default). */
export function withOption(value: Record<string, unknown> | undefined, key: string, next: unknown): Record<string, unknown> {
  const out = { ...(value ?? {}) };
  if (next === undefined) delete out[key];
  else out[key] = next;
  return out;
}

// --- playlist conflict mode -----------------------------------------------------------------------------------------

export const CONFLICT_LABELS: Record<PlaylistConflict, { label: string; description: string }> = {
  separate: { label: "Keep both", description: "The imported playlist is created beside yours." },
  merge: { label: "Merge", description: "Only the tracks yours doesn’t have yet are added (duplicates the source has on purpose are kept)." },
  append: { label: "Add to the end", description: "The source’s tracks are added after yours." },
  replace: { label: "Replace", description: "Your playlist’s tracks are replaced by the source’s. The preview lists every playlist this changes and asks you to confirm; the old tracks are kept for rollback." },
  skip: { label: "Skip it", description: "Your playlist stays as it is and the source’s isn’t imported." },
  ask: { label: "Ask me", description: "The playlist waits in the review queue for your choice." },
};

const CONFLICT_CATEGORIES = ["playlists", "smart_playlists"] as const satisfies readonly MigrationCategory[];

/** The conflict mode a category runs with: its own, else the plan's `playlist_conflict`. */
export function conflictOf(plan: Pick<PlanView, "categories" | "playlist_conflict">, category: (typeof CONFLICT_CATEGORIES)[number] = "playlists"): PlaylistConflict {
  return plan.categories[category]?.conflict ?? plan.playlist_conflict;
}

/**
 * The plan change for a new conflict mode: the plan's `playlist_conflict`, and the categories too when one of them
 * set its own mode (which would otherwise win over the plan's).
 */
export function conflictChange(plan: Pick<PlanView, "categories">, mode: PlaylistConflict): Partial<PlanInput> {
  const change: Partial<PlanInput> = { playlist_conflict: mode };
  const own = CONFLICT_CATEGORIES.filter((c) => plan.categories[c]?.conflict !== undefined && plan.categories[c]?.conflict !== mode);
  if (own.length) {
    const categories: Partial<Record<MigrationCategory, Partial<CategoryChoice>>> = { ...plan.categories };
    for (const c of own) {
      const choice = plan.categories[c] as CategoryChoice;
      categories[c] = Object.fromEntries(Object.entries(choice).filter(([key]) => key !== "conflict")) as Partial<CategoryChoice>;
    }
    change.categories = categories;
  }
  return change;
}

/** The plan change choosing what happens to one smart playlist with untranslatable rules (null: the plan's choice). */
export function perPlaylistChange(plan: Pick<PlanView, "categories">, sourceId: string, mode: UntranslatableMode | null): Partial<PlanInput> {
  const current = plan.categories.smart_playlists ?? { enabled: true, options: {} };
  const options = { ...(current.options ?? {}) };
  const per = { ...smartOptions(options).per_playlist };
  if (mode === null) delete per[sourceId];
  else per[sourceId] = mode;
  options.per_playlist = per;
  return { categories: { ...plan.categories, smart_playlists: { ...current, options } } };
}

// --- smart playlist compatibility -------------------------------------------------------------------------------------

export const SMART_OUTCOMES = ["smart", "partial", "snapshot", "review", "skip", "fail"] as const;
export type SmartOutcome = (typeof SMART_OUTCOMES)[number];

export const OUTCOME_LABELS: Record<SmartOutcome, string> = {
  smart: "Smart playlist",
  partial: "Smart, some rules left out",
  snapshot: "Snapshot of its tracks",
  review: "Waits for your decision",
  skip: "Skipped",
  fail: "Can’t be imported",
};

export const OUTCOME_TONES: Record<SmartOutcome, "good" | "warning" | "bad" | "neutral"> = {
  smart: "good",
  partial: "warning",
  snapshot: "neutral",
  review: "warning",
  skip: "neutral",
  fail: "bad",
};

/** One row of the compatibility table (server `smart.py` `_row`). */
export interface CompatibilityRow {
  source_id: string;
  name: string;
  format: string;
  outcome: SmartOutcome;
  mode: UntranslatableMode;
  entries: number;
  conditions?: number;
  translated?: number;
  untranslated?: string[];
  notes?: string[];
  /** Whether it can be created without its untranslated rules (some translate, or it had none to begin with). */
  can_create_without?: boolean;
  sort?: string;
  sort_direction?: "asc" | "desc";
  limit_tracks?: number | null;
  reason?: string;
}

export interface SmartCompatibilitySummary {
  rows: CompatibilityRow[];
  /** How many smart playlists the source has (the table lists the first 200). */
  total: number | null;
  counts: Record<SmartOutcome, number>;
  complete: boolean;
  untranslatable: UntranslatableMode;
}

function int(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

/** The compatibility table of a preview, or null when the migration doesn't import smart playlists. */
export function smartCompatibility(preview: PreviewDocument | null | undefined): SmartCompatibilitySummary | null {
  const estimate = preview?.categories?.smart_playlists;
  if (!estimate || estimate.unavailable) return null;
  const details = estimate.details ?? {};
  const raw = Array.isArray(details.compatibility) ? (details.compatibility as unknown[]) : [];
  const rows = raw.filter((r): r is CompatibilityRow => {
    if (!r || typeof r !== "object") return false;
    const row = r as Record<string, unknown>;
    return typeof row.source_id === "string" && typeof row.outcome === "string" && (SMART_OUTCOMES as readonly string[]).includes(row.outcome);
  });
  return {
    rows,
    total: estimate.records,
    counts: { smart: int(details.smart), partial: int(details.partial), snapshot: int(details.snapshots), review: int(details.review), skip: int(details.skipped), fail: int(details.failed) },
    complete: details.complete !== false,
    untranslatable: isMode(details.untranslatable) ? details.untranslatable : "keep",
  };
}

const SORT_LABELS: Record<string, string> = {
  added: "date added",
  title: "title",
  artist: "artist",
  album: "album",
  year: "release year",
  last_played: "last played",
  play_count: "play count",
  rating: "rating",
  bpm: "BPM",
  duration: "duration",
  random: "random order",
};

/** "Sorted by play count, highest first; at most 50 tracks" for a row's translated sort and limit. */
export function sortSummary(row: Pick<CompatibilityRow, "sort" | "sort_direction" | "limit_tracks">): string | null {
  if (!row.sort) return null;
  const label = SORT_LABELS[row.sort] ?? row.sort.replace(/_/g, " ");
  const direction = row.sort === "random" ? "" : row.sort_direction === "asc" ? ", ascending" : ", descending";
  const limit = row.limit_tracks ? `; at most ${row.limit_tracks.toLocaleString()} tracks` : "";
  return `Sorted by ${label}${direction}${limit}`;
}

/** Whether a row's outcome still depends on the untranslatable choice (a per-playlist choice changes it). */
export function choosable(row: CompatibilityRow): boolean {
  return (row.untranslated?.length ?? 0) > 0 && row.outcome !== "skip";
}
