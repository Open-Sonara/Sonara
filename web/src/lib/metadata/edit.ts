import type {
  AlbumEditBody,
  AlbumType,
  ArtistEditBody,
  BulkEditBody,
  EntityMetadata,
  MetadataField,
  TrackEditBody,
  TrackMetadata,
} from "@/lib/api/types";
import { ALBUM_TYPES } from "@/lib/api/types";
import { MAX_TRACK_GENRES } from "./genre-tree";
import { isLanguageCode, normalizeLanguageCode } from "./languages";

export const MAX_BULK_TRACKS = 1000;

export type Tri = "yes" | "no" | "unknown";

/** Locks keyed by lock name ("album" covers album + album artist, "genres" covers genre_ids). */
export type LockState = Record<string, boolean>;

// ---------------------------------------------------------------------------
// Value helpers

const text = (v: string) => v.trim();
const textOrNull = (v: string) => (v.trim() ? v.trim() : null);
const list = (v: string[]) => v.map((x) => x.trim()).filter(Boolean);
const intOrNull = (v: string) => (v.trim() === "" ? null : Number(v.trim()));
const triValue = (v: Tri) => (v === "yes" ? true : v === "no" ? false : null);
export const triFrom = (v: unknown): Tri => (v === true ? "yes" : v === false ? "no" : "unknown");
const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));
const strList = (v: unknown) => (Array.isArray(v) ? v.map((x) => (typeof x === "string" ? x : str((x as { name?: unknown })?.name))) : []);

/**
 * One editable field: `form` is the form-state key, `body` the request key,
 * `lock` the lock name, `value` turns form state into the request value.
 */
export interface FieldSpec<S> {
  form: keyof S & string;
  body: string;
  lock: string;
  value: (state: S) => unknown;
}

export interface FormDiff {
  changes: Record<string, unknown>;
  lock: string[];
  unlock: string[];
  /** Lock names that the edit locks implicitly. */
  edited: Set<string>;
}

/**
 * Only fields whose request value differs are sent (each edited field is
 * locked by the server). Lock toggles are sent for fields that weren't edited;
 * the API rejects editing and unlocking the same field.
 */
export function diffForm<S>(specs: FieldSpec<S>[], initial: S, current: S, initialLocks: LockState, currentLocks: LockState): FormDiff {
  const changes: Record<string, unknown> = {};
  const edited = new Set<string>();
  for (const spec of specs) {
    const before = spec.value(initial);
    const after = spec.value(current);
    if (JSON.stringify(before) !== JSON.stringify(after)) {
      changes[spec.body] = after;
      edited.add(spec.lock);
    }
  }
  const lockNames = [...new Set(specs.map((s) => s.lock))];
  const lock = lockNames.filter((name) => !edited.has(name) && Boolean(currentLocks[name]) && !initialLocks[name]);
  const unlock = lockNames.filter((name) => !edited.has(name) && !currentLocks[name] && Boolean(initialLocks[name]));
  return { changes, lock, unlock, edited };
}

export function hasChanges(diff: FormDiff): boolean {
  return Object.keys(diff.changes).length > 0 || diff.lock.length > 0 || diff.unlock.length > 0;
}

function withLocks<B extends object>(diff: FormDiff): B {
  return {
    ...diff.changes,
    ...(diff.lock.length ? { lock: diff.lock } : {}),
    ...(diff.unlock.length ? { unlock: diff.unlock } : {}),
  } as B;
}

// ---------------------------------------------------------------------------
// Track

export interface TrackFormState {
  title: string;
  artists: string[];
  featured_artists: string[];
  album: string;
  album_artist: string;
  track_number: string;
  disc_number: string;
  year: string;
  explicit: Tri;
  isrc: string;
  composer: string;
  genre_ids: string[];
  mood_ids: string[];
  activity_ids: string[];
  /** BCP 47 codes. */
  languages: string[];
}

export const TRACK_FIELDS: FieldSpec<TrackFormState>[] = [
  { form: "title", body: "title", lock: "title", value: (s) => text(s.title) },
  { form: "artists", body: "artists", lock: "artists", value: (s) => list(s.artists) },
  { form: "featured_artists", body: "featured_artists", lock: "featured_artists", value: (s) => list(s.featured_artists) },
  { form: "album", body: "album", lock: "album", value: (s) => textOrNull(s.album) },
  { form: "album_artist", body: "album_artist", lock: "album", value: (s) => textOrNull(s.album_artist) },
  { form: "track_number", body: "track_number", lock: "track_number", value: (s) => intOrNull(s.track_number) },
  { form: "disc_number", body: "disc_number", lock: "disc_number", value: (s) => intOrNull(s.disc_number) },
  { form: "year", body: "year", lock: "year", value: (s) => intOrNull(s.year) },
  { form: "explicit", body: "explicit", lock: "explicit", value: (s) => triValue(s.explicit) },
  { form: "isrc", body: "isrc", lock: "isrc", value: (s) => (textOrNull(s.isrc) ? normalizeIsrc(s.isrc) : null) },
  { form: "composer", body: "composer", lock: "composer", value: (s) => textOrNull(s.composer) },
  { form: "genre_ids", body: "genre_ids", lock: "genres", value: (s) => [...s.genre_ids].sort() },
  { form: "mood_ids", body: "mood_ids", lock: "moods", value: (s) => [...s.mood_ids].sort() },
  { form: "activity_ids", body: "activity_ids", lock: "activities", value: (s) => [...s.activity_ids].sort() },
  { form: "languages", body: "languages", lock: "languages", value: (s) => s.languages.map((c) => normalizeLanguageCode(c) ?? c.trim()) },
];

/** The lock name for a track form field. */
export function trackLockName(field: keyof TrackFormState): string {
  return TRACK_FIELDS.find((f) => f.form === field)?.lock ?? field;
}

export function trackFormFromMetadata(meta: Pick<TrackMetadata, "fields">): TrackFormState {
  const f = meta.fields;
  const value = (name: string) => f[name]?.value;
  const genres = value("genres");
  const ids = (v: unknown) => (Array.isArray(v) ? v.map((x) => String((x as { id: unknown }).id)) : []);
  const languages = value("languages");
  return {
    title: str(value("title")),
    artists: strList(value("artists")),
    featured_artists: strList(value("featured_artists")),
    album: str(value("album")),
    album_artist: str(value("album_artist")),
    track_number: str(value("track_number")),
    disc_number: str(value("disc_number")),
    year: str(value("year")),
    explicit: triFrom(value("explicit")),
    isrc: str(value("isrc")),
    composer: str(value("composer")),
    genre_ids: ids(genres),
    mood_ids: ids(value("moods")),
    activity_ids: ids(value("activities")),
    languages: Array.isArray(languages) ? languages.map((l) => String(typeof l === "string" ? l : (l as { code: unknown }).code)) : [],
  };
}

export function locksFromFields(fields: Record<string, MetadataField>): LockState {
  const out: LockState = {};
  for (const [name, field] of Object.entries(fields)) {
    const key = name === "album_artist" ? "album" : name;
    out[key] = Boolean(out[key]) || Boolean(field.locked);
  }
  return out;
}

export function trackEditBody(initial: TrackFormState, current: TrackFormState, initialLocks: LockState, currentLocks: LockState): TrackEditBody {
  const diff = diffForm(TRACK_FIELDS, initial, current, initialLocks, currentLocks);
  // Album and album artist are one identity: send both when either changes so the pair stays consistent.
  if ("album" in diff.changes || "album_artist" in diff.changes) {
    const album = textOrNull(current.album);
    diff.changes.album = album;
    diff.changes.album_artist = album === null ? null : textOrNull(current.album_artist);
  }
  return withLocks<TrackEditBody>(diff);
}

export function trackDiff(initial: TrackFormState, current: TrackFormState, initialLocks: LockState, currentLocks: LockState): FormDiff {
  return diffForm(TRACK_FIELDS, initial, current, initialLocks, currentLocks);
}

export function normalizeIsrc(value: string): string {
  return value.replace(/[\s-]/g, "").toUpperCase();
}

const WHOLE = /^\d+$/;

export function validateTrackForm(state: TrackFormState): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!state.title.trim()) errors.title = "A track needs a title.";
  if (list(state.artists).length === 0) errors.artists = "Add at least one artist.";
  if (state.album_artist.trim() && !state.album.trim()) errors.album_artist = "Set an album title too.";
  for (const field of ["track_number", "disc_number"] as const) {
    const v = state[field].trim();
    if (v && (!WHOLE.test(v) || Number(v) < 1 || Number(v) > 9999)) errors[field] = "Use a whole number from 1, or leave it empty.";
  }
  const year = state.year.trim();
  if (year && (!WHOLE.test(year) || Number(year) < 1000 || Number(year) > 9999)) errors.year = "Use a four-digit year, or leave it empty.";
  const isrc = state.isrc.trim();
  if (isrc && !/^[A-Z]{2}[A-Z0-9]{3}\d{7}$/.test(normalizeIsrc(isrc))) errors.isrc = "An ISRC is 12 characters, e.g. USRC17607839.";
  if (state.genre_ids.length > MAX_TRACK_GENRES) errors.genre_ids = `Up to ${MAX_TRACK_GENRES} genres per track.`;
  if (state.mood_ids.length > 20) errors.mood_ids = "Up to 20 moods per track.";
  if (state.activity_ids.length > 20) errors.activity_ids = "Up to 20 activities per track.";
  const badLanguage = state.languages.find((c) => !isLanguageCode(c));
  if (badLanguage) errors.languages = `“${badLanguage}” isn’t a language code (e.g. en, ja, pt-BR, zxx).`;
  else if (state.languages.length > 10) errors.languages = "Up to 10 languages per track.";
  return errors;
}

// ---------------------------------------------------------------------------
// Bulk edit

export const BULK_FIELDS = ["artists", "featured_artists", "album", "disc_number", "year", "explicit", "composer", "genres"] as const;
export type BulkField = (typeof BULK_FIELDS)[number];
export type BulkLockAction = "keep" | "lock" | "unlock";
export type GenreMode = "set" | "add_remove";

export interface BulkFormState {
  /** Which fields to set on every selected track. */
  apply: Record<BulkField, boolean>;
  artists: string[];
  featured_artists: string[];
  album: string;
  album_artist: string;
  disc_number: string;
  year: string;
  explicit: Tri;
  composer: string;
  genreMode: GenreMode;
  genre_ids: string[];
  add_genre_ids: string[];
  remove_genre_ids: string[];
  locks: Record<BulkField, BulkLockAction>;
}

export function emptyBulkForm(): BulkFormState {
  const none = Object.fromEntries(BULK_FIELDS.map((f) => [f, false])) as Record<BulkField, boolean>;
  const keep = Object.fromEntries(BULK_FIELDS.map((f) => [f, "keep"])) as Record<BulkField, BulkLockAction>;
  return {
    apply: none,
    artists: [],
    featured_artists: [],
    album: "",
    album_artist: "",
    disc_number: "",
    year: "",
    explicit: "unknown",
    composer: "",
    genreMode: "set",
    genre_ids: [],
    add_genre_ids: [],
    remove_genre_ids: [],
    locks: keep,
  };
}

/** The request for "Edit N tracks": only applied fields; set fields are locked by the server, so their lock action is dropped. */
export function bulkEditBody(trackIds: string[], state: BulkFormState): BulkEditBody {
  const body: BulkEditBody = { track_ids: trackIds };
  const a = state.apply;
  if (a.artists) body.artists = list(state.artists);
  if (a.featured_artists) body.featured_artists = list(state.featured_artists);
  if (a.album) {
    body.album = textOrNull(state.album);
    body.album_artist = textOrNull(state.album_artist);
  }
  if (a.disc_number) body.disc_number = intOrNull(state.disc_number);
  if (a.year) body.year = intOrNull(state.year);
  if (a.explicit) body.explicit = triValue(state.explicit);
  if (a.composer) body.composer = textOrNull(state.composer);
  if (a.genres) {
    if (state.genreMode === "set") body.genre_ids = [...state.genre_ids];
    else {
      if (state.add_genre_ids.length) body.add_genre_ids = [...state.add_genre_ids];
      if (state.remove_genre_ids.length) body.remove_genre_ids = [...state.remove_genre_ids];
    }
  }
  const lock = BULK_FIELDS.filter((f) => !a[f] && state.locks[f] === "lock");
  const unlock = BULK_FIELDS.filter((f) => !a[f] && state.locks[f] === "unlock");
  if (lock.length) body.lock = lock;
  if (unlock.length) body.unlock = unlock;
  return body;
}

export function bulkHasChanges(body: BulkEditBody): boolean {
  return Object.keys(body).some((k) => k !== "track_ids");
}

export function validateBulkForm(state: BulkFormState, count: number): Record<string, string> {
  const errors: Record<string, string> = {};
  if (count < 1 || count > MAX_BULK_TRACKS) errors.form = `Select between 1 and ${MAX_BULK_TRACKS.toLocaleString()} tracks.`;
  const a = state.apply;
  if (a.artists && list(state.artists).length === 0) errors.artists = "Add at least one artist.";
  if (a.album && state.album_artist.trim() && !state.album.trim()) errors.album_artist = "Set an album title too.";
  const disc = state.disc_number.trim();
  if (a.disc_number && disc && (!WHOLE.test(disc) || Number(disc) < 1)) errors.disc_number = "Use a whole number from 1, or leave it empty.";
  const year = state.year.trim();
  if (a.year && year && (!WHOLE.test(year) || Number(year) < 1000 || Number(year) > 9999)) errors.year = "Use a four-digit year, or leave it empty.";
  if (a.genres) {
    if (state.genreMode === "set" && state.genre_ids.length > MAX_TRACK_GENRES) errors.genres = `Up to ${MAX_TRACK_GENRES} genres per track.`;
    if (state.genreMode === "add_remove" && state.add_genre_ids.length === 0 && state.remove_genre_ids.length === 0) {
      errors.genres = "Choose genres to add or remove.";
    }
    if (state.genreMode === "add_remove" && state.add_genre_ids.length > MAX_TRACK_GENRES) errors.genres = `Add up to ${MAX_TRACK_GENRES} genres at once.`;
  }
  return errors;
}

// ---------------------------------------------------------------------------
// Album and artist

export interface AlbumFormState {
  title: string;
  album_artist: string;
  release_year: string;
  release_date: string;
  original_year: string;
  label: string;
  album_type: AlbumType;
  compilation: boolean;
}

export const ALBUM_FIELDS: FieldSpec<AlbumFormState>[] = [
  { form: "title", body: "title", lock: "title", value: (s) => text(s.title) },
  { form: "album_artist", body: "album_artist", lock: "album_artist", value: (s) => text(s.album_artist) },
  { form: "release_year", body: "release_year", lock: "release_year", value: (s) => intOrNull(s.release_year) },
  { form: "release_date", body: "release_date", lock: "release_date", value: (s) => textOrNull(s.release_date) },
  { form: "original_year", body: "original_year", lock: "original_year", value: (s) => intOrNull(s.original_year) },
  { form: "label", body: "label", lock: "label", value: (s) => textOrNull(s.label) },
  { form: "album_type", body: "album_type", lock: "album_type", value: (s) => s.album_type },
  { form: "compilation", body: "compilation", lock: "compilation", value: (s) => s.compilation },
];

export function albumFormFromMetadata(meta: Pick<EntityMetadata, "fields">): AlbumFormState {
  const v = (name: string) => meta.fields[name]?.value;
  const artist = v("album_artist");
  const type = str(v("album_type"));
  return {
    title: str(v("title")),
    album_artist: typeof artist === "object" && artist !== null ? str((artist as { name?: unknown }).name) : str(artist),
    release_year: str(v("release_year")),
    release_date: str(v("release_date")),
    original_year: str(v("original_year")),
    label: str(v("label")),
    album_type: (ALBUM_TYPES as readonly string[]).includes(type) ? (type as AlbumType) : "album",
    compilation: v("compilation") === true,
  };
}

export function albumEditBody(initial: AlbumFormState, current: AlbumFormState, initialLocks: LockState, currentLocks: LockState): AlbumEditBody {
  return withLocks<AlbumEditBody>(diffForm(ALBUM_FIELDS, initial, current, initialLocks, currentLocks));
}

export function validateAlbumForm(state: AlbumFormState): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!state.title.trim()) errors.title = "An album needs a title.";
  if (!state.album_artist.trim()) errors.album_artist = "An album needs an album artist.";
  for (const field of ["release_year", "original_year"] as const) {
    const v = state[field].trim();
    if (v && (!WHOLE.test(v) || Number(v) < 1000 || Number(v) > 9999)) errors[field] = "Use a four-digit year, or leave it empty.";
  }
  const date = state.release_date.trim();
  if (date && (!/^\d{4}-\d{2}-\d{2}$/.test(date) || Number.isNaN(Date.parse(`${date}T00:00:00Z`)))) errors.release_date = "Use a date like 2013-05-17.";
  return errors;
}

export interface ArtistFormState {
  name: string;
  sort_name: string;
}

export const ARTIST_FIELDS: FieldSpec<ArtistFormState>[] = [
  { form: "name", body: "name", lock: "name", value: (s) => text(s.name) },
  { form: "sort_name", body: "sort_name", lock: "sort_name", value: (s) => text(s.sort_name) },
];

export function artistFormFromMetadata(meta: Pick<EntityMetadata, "fields">): ArtistFormState {
  return { name: str(meta.fields.name?.value), sort_name: str(meta.fields.sort_name?.value) };
}

export function artistEditBody(initial: ArtistFormState, current: ArtistFormState, initialLocks: LockState, currentLocks: LockState): ArtistEditBody {
  return withLocks<ArtistEditBody>(diffForm(ARTIST_FIELDS, initial, current, initialLocks, currentLocks));
}

export function validateArtistForm(state: ArtistFormState): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!state.name.trim()) errors.name = "An artist needs a name.";
  if (!state.sort_name.trim()) errors.sort_name = "Give a sort name, e.g. “Beatles, The”.";
  return errors;
}
