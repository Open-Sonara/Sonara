/**
 * Sonara Blend (Phase 42), W1: editing a Blend's settings (`PATCH /blends/{id}`, docs/API.md "Blends and their
 * settings"). Objects in `settings` are merged on the server and lists and values replace, so a change is sent as the
 * smallest object that says it (`settingsChanges`). Edits are optimistic: they carry `expected_version`; when somebody
 * else saved first (409 `conflict`, or a newer Blend arrives while editing) the edits are put on top of what is there
 * now (`rebase`) and the fields others changed are listed (`changedPaths`, `pathLabel`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { BlendDetail, BlendSettings, BlendUpdate } from "./types";

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type Obj = { [key: string]: Json };

const isObject = (value: unknown): value is Obj => typeof value === "object" && value !== null && !Array.isArray(value);

/** Deep equality for JSON values (key order doesn't matter). */
export function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => same(v, b[i]));
  if (isObject(a) && isObject(b)) {
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    for (const key of keys) if (!same(a[key], b[key])) return false;
    return true;
  }
  return false;
}

/** What `after` changes in `before`, as the server merges it: objects only with the keys that differ, everything else
 * whole. Empty when nothing changed. */
export function objectChanges(before: unknown, after: unknown): Obj {
  const out: Obj = {};
  if (!isObject(after)) return out;
  const was = isObject(before) ? before : {};
  for (const [key, value] of Object.entries(after)) {
    if (same(was[key], value)) continue;
    out[key] = isObject(value) && isObject(was[key]) ? objectChanges(was[key], value) : (value as Json);
  }
  return out;
}

/** `changes` merged into `base` the way the server does it (objects merged, the rest replaced). A new object. */
export function applyChanges<T>(base: T, changes: Obj): T {
  if (!isObject(base)) return structuredClone(changes) as T;
  const out: Obj = structuredClone(base as Obj);
  for (const [key, value] of Object.entries(changes)) {
    out[key] = isObject(value) && isObject(out[key]) ? applyChanges(out[key], value) : structuredClone(value);
  }
  return out as T;
}

/** Every path ("rules.length.value") whose value differs between `a` and `b`. */
export function changedPaths(a: unknown, b: unknown, prefix = ""): string[] {
  if (isObject(a) && isObject(b)) {
    const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
    return keys.flatMap((key) => changedPaths(a[key], b[key], prefix ? `${prefix}.${key}` : key));
  }
  return same(a, b) ? [] : [prefix];
}

// --- one Blend's editable fields ------------------------------------------------------------------------------------

/** What the settings page edits: the Blend's own fields and its settings. The cover (W2) and modules (W3) save on their
 * own; they're in `settings` here only so nothing is lost when the rest is saved. */
export interface BlendDraft {
  name: string;
  description: string;
  type: string;
  timezone: string;
  /** ISO, null: no end. */
  expires_at: string | null;
  allow_guests: boolean;
  paused: boolean;
  settings: BlendSettings;
}

export function draftOf(blend: BlendDetail): BlendDraft {
  return {
    name: blend.name,
    description: blend.description,
    type: blend.type,
    timezone: blend.timezone,
    expires_at: blend.expires_at,
    allow_guests: blend.allow_guests,
    paused: blend.status === "paused",
    settings: structuredClone(blend.settings),
  };
}

const PLAIN = ["name", "description", "type", "timezone", "expires_at", "allow_guests", "paused"] as const;
/** Saved elsewhere on the page (W2's cover, W3's modules): never sent from here. */
const ELSEWHERE = new Set(["settings.artwork", "settings.rules.extensions"]);

/** The changes of a draft against what it was made from, as a `PATCH` body without the version. */
export function draftChanges(base: BlendDraft, draft: BlendDraft): BlendUpdate {
  const body: BlendUpdate = {};
  for (const key of PLAIN) if (!same(base[key], draft[key])) (body as Record<string, unknown>)[key] = draft[key];
  const settings = objectChanges(base.settings, draft.settings);
  delete settings.artwork;
  if (isObject(settings.rules)) {
    delete settings.rules.extensions;
    if (Object.keys(settings.rules).length === 0) delete settings.rules;
  }
  if (Object.keys(settings).length > 0) body.settings = settings;
  return body;
}

/** Whether a draft says anything new. */
export function hasChanges(base: BlendDraft, draft: BlendDraft): boolean {
  return Object.keys(draftChanges(base, draft)).length > 0;
}

/**
 * Somebody saved while this person was editing: their edits on top of what is there now. `conflicts` are the paths both
 * changed (theirs win: the person sees them and decides), `others` what only the others changed.
 */
export function rebase(base: BlendDraft, mine: BlendDraft, theirs: BlendDraft): { draft: BlendDraft; others: string[]; conflicts: string[] } {
  const own = new Set(changedPaths(base, mine).filter((p) => !isElsewhere(p)));
  const others = changedPaths(base, theirs).filter((p) => !isElsewhere(p));
  const changes = draftChanges(base, mine);
  const { settings, ...plain } = changes;
  const draft: BlendDraft = { ...applyChanges(theirs, plain as Obj), settings: applyChanges(theirs.settings, (settings ?? {}) as Obj) };
  const conflicts = others.filter((p) => own.has(p) && !same(at(mine, p), at(theirs, p)));
  return { draft, others, conflicts };
}

function isElsewhere(path: string): boolean {
  return [...ELSEWHERE].some((p) => path === p || path.startsWith(`${p}.`));
}

function at(value: unknown, path: string): unknown {
  return path.split(".").reduce<unknown>((v, key) => (isObject(v) ? v[key] : undefined), value);
}

// --- words for fields -----------------------------------------------------------------------------------------------

const LABELS: Record<string, string> = {
  name: "Name",
  description: "Description",
  type: "Type",
  timezone: "Time zone",
  expires_at: "End date",
  allow_guests: "Guests",
  paused: "Paused",
  "settings.mode": "Mode",
  "settings.weighting": "How people count",
  "settings.rules.length": "Length",
  "settings.rules.familiarity": "Familiar or new",
  "settings.rules.allow_unfamiliar": "Music nobody knows yet",
  "settings.rules.pools": "Where tracks come from",
  "settings.rules.artist_max": "Tracks per artist",
  "settings.rules.album_max": "Tracks per album",
  "settings.rules.versions": "Versions",
  "settings.rules.content.explicit": "Clean music only",
  "settings.rules.content.genres": "Genres",
  "settings.rules.content.languages": "Languages",
  "settings.rules.content.decades": "Decades",
  "settings.rules.content.artists_exclude": "Artists left out",
  "settings.rules.max_track_age_days": "Recently added music only",
  "settings.rules.no_repeat_days": "Days before a track comes back",
  "settings.rules.turnover": "How much changes",
  "settings.rules.availability": "Who can play the tracks",
  "settings.rules.order": "Order",
  "settings.rules.sound": "Sound",
  "settings.rules.bridges": "Music that connects tastes",
  "settings.rules.nostalgia": "Years to look back at",
  "settings.rules.external_discoveries": "Music from outside the library",
  "settings.rules.extensions": "Modules",
  "settings.voting": "Voting",
  "settings.refresh": "Refresh",
  "settings.permissions": "What roles may do",
  "settings.sharing_request": "What it asks of people",
  "settings.library": "Collections",
  "settings.artwork": "Cover",
};

/** Words for a changed field: the closest known one above it. */
export function pathLabel(path: string): string {
  const parts = path.split(".");
  for (let n = parts.length; n > 0; n--) {
    const label = LABELS[parts.slice(0, n).join(".")];
    if (label) return label;
  }
  return path;
}

/** The fields among `paths`, each once, in words. */
export function pathLabels(paths: readonly string[]): string[] {
  return [...new Set(paths.map(pathLabel))];
}

/** Server field errors (`rules.length.value`; `body.` already taken off) by the path of the draft
 * (`settings.rules.length.value`). Names that aren't settings stay as they are. */
export function draftErrors(fields: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [path, message] of Object.entries(fields)) {
    const section = path.split(".")[0];
    out[SETTING_SECTIONS.has(section) ? `settings.${path}` : path] = message;
  }
  return out;
}

const SETTING_SECTIONS = new Set(["mode", "weighting", "rules", "voting", "refresh", "permissions", "sharing_request", "library", "artwork"]);

// --- checks before asking the server ----------------------------------------------------------------------------------

const whole = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v);

/** What the server would refuse in these settings, by the path of the draft (`settings.rules.length.value`), in words.
 * The server checks the same (and has the last word). */
export function settingsProblems(s: BlendSettings, limits: { max_tracks: number; max_participants: number }): Record<string, string> {
  const out: Record<string, string> = {};
  const range = (path: string, v: unknown, min: number, max: number) => {
    if (!whole(v) || v < min || v > max) out[path] = `Enter a whole number from ${min.toLocaleString("en-US")} to ${max.toLocaleString("en-US")}.`;
  };
  const optional = (path: string, v: unknown, min: number, max: number) => {
    if (v !== null) range(path, v, min, max);
  };
  const r = s.rules;
  if (r.length.unit === "tracks") range("settings.rules.length.value", r.length.value, 10, Math.min(500, limits.max_tracks));
  else range("settings.rules.length.value", r.length.value, 30, 1440);
  range("settings.rules.familiarity", r.familiarity, 0, 100);
  range("settings.rules.artist_max", r.artist_max, 1, 100);
  range("settings.rules.album_max", r.album_max, 1, 100);
  range("settings.rules.no_repeat_days", r.no_repeat_days, 0, 365);
  optional("settings.rules.max_track_age_days", r.max_track_age_days, 1, 36500);
  range("settings.rules.turnover.min", r.turnover.min, 0, 100);
  range("settings.rules.turnover.max", r.turnover.max, 0, 100);
  if (whole(r.turnover.min) && whole(r.turnover.max) && r.turnover.min > r.turnover.max) out["settings.rules.turnover.min"] = "The smallest share of new tracks can’t be above the largest.";
  optional("settings.rules.sound.energy_min", r.sound.energy_min, 0, 100);
  optional("settings.rules.sound.danceability_min", r.sound.danceability_min, 0, 100);
  optional("settings.rules.sound.bpm_min", r.sound.bpm_min, 40, 250);
  optional("settings.rules.sound.bpm_max", r.sound.bpm_max, 40, 250);
  if (whole(r.sound.bpm_min) && whole(r.sound.bpm_max) && r.sound.bpm_min > r.sound.bpm_max) out["settings.rules.sound.bpm_min"] = "The lowest tempo can’t be above the highest.";
  if (r.nostalgia) {
    optional("settings.rules.nostalgia.from_year", r.nostalgia.from_year, 1900, 2100);
    optional("settings.rules.nostalgia.to_year", r.nostalgia.to_year, 1900, 2100);
    const { from_year: a, to_year: b } = r.nostalgia;
    if (whole(a) && whole(b) && a > b) out["settings.rules.nostalgia.from_year"] = "The first year can’t be after the last.";
  }
  if (s.mode === "custom") {
    for (const [key, v] of Object.entries(r.pools)) range(`settings.rules.pools.${key}`, v, 0, 10);
    if (!Object.values(r.pools).some((v) => whole(v) && v > 0)) out["settings.rules.pools"] = "Choose at least one source for the tracks.";
  }
  if (s.mode === "discovery" && !r.allow_unfamiliar) out["settings.rules.allow_unfamiliar"] = "The discovery mode needs unfamiliar music. Allow it or choose another mode.";
  range("settings.voting.open_days", s.voting.open_days, 1, 90);
  if (s.voting.rule === "threshold") {
    range("settings.voting.threshold.value", s.voting.threshold.value, 1, 100);
    if (s.voting.threshold.unit === "votes" && whole(s.voting.threshold.value) && s.voting.threshold.value > limits.max_participants)
      out["settings.voting.threshold.value"] = `A Blend has at most ${limits.max_participants} participants, so that many votes can’t come in.`;
  }
  return out;
}
