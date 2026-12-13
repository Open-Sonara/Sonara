/**
 * Sonara Time Machine (Phase 41), W3: how a share snapshot reads. Snapshots are frozen JSON the server built for each
 * subject (`services/timemachine/*` `_share`/`share_snapshot`), already redacted. Library things are named by
 * `track_id`, `album_id`, `artist_id` (or a nested `track`/`album`/`artist` with an `id`) and songs by `composition_id`;
 * recipients get what their own restrictions hide replaced by `{ hidden: true, label: "A recording you can't access" }`
 * (keeping only its `type`/`kind`/`position` and numbers: never a title), the whole snapshot too when its subject is
 * hidden (an artist journey of an artist they can't see). `snapshotModel` turns
 * any of them into one plain model (title, dates, facts, lists) that both the share preview and "Shared with me" show,
 * so the owner sees exactly what recipients see, and that the image card is drawn from. Unknown fields are ignored;
 * nothing here invents a value the snapshot doesn't carry.
 * Not desktop-synced; no `next/*` imports.
 */
import { COVERAGE_STATE_LABELS, isCoverageState } from "./coverage";
import { countLabel, formatDay, formatInstantDay, formatListening } from "./format";
import { subjectLabel, type Snapshot } from "./shares";

export interface SnapshotRow {
  label: string;
  detail: string | null;
  /** Something the recipient's restrictions hide (shown without its name). */
  hidden: boolean;
}

export interface SnapshotSection {
  title: string;
  rows: SnapshotRow[];
}

export interface SnapshotModel {
  kind: string;
  /** "Memory", "Listening era"… */
  kindLabel: string;
  title: string;
  /** Dates or periods ("June 2017", "March 2019 – September 2021"). */
  subtitle: string | null;
  /** A memory: words the owner wrote (said as "Written by …"). */
  writtenByOwner: boolean;
  /** The owner's own words (a memory's note, an era's description), when they weren't left out. */
  note: string | null;
  tags: string[];
  facts: { label: string; value: string }[];
  sections: SnapshotSection[];
  /** What may be incomplete, in words. */
  warnings: string[];
}

// --- reading JSON ---------------------------------------------------------------------------------------------------

type Json = Record<string, unknown>;

function obj(value: unknown): Json | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : null;
}

function arr(value: unknown): Json[] {
  return Array.isArray(value) ? value.map(obj).filter((v): v is Json => v !== null) : [];
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** A snapshot's date as it reads: a day ("12 June 2017"), a month ("June 2017"), a year, or an instant's day. */
export function snapshotDate(value: unknown): string | null {
  const text = str(value);
  if (!text) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return formatDay(text, "long");
  const m = /^(\d{4})-(\d{2})$/.exec(text);
  if (m) return `${MONTHS[Number(m[2]) - 1] ?? m[2]} ${m[1]}`;
  if (/^\d{4}$/.test(text)) return text;
  if (/^\d{4}-\d{2}-\d{2}T/.test(text)) return formatInstantDay(text, "long");
  return text;
}

/** "March 2019 – September 2021" (one value when both read the same). */
export function snapshotSpan(start: unknown, end: unknown): string | null {
  const a = snapshotDate(start);
  const b = snapshotDate(end);
  if (a && b) return a === b ? a : `${a} – ${b}`;
  return a ?? b;
}

function percentText(share: unknown): string | null {
  const v = num(share);
  if (v === null) return null;
  const p = v * 100;
  return p > 0 && p < 1 ? "<1%" : `${Math.round(p)}%`;
}

/** A track's length ("3:07"). */
function trackLength(ms: number): string {
  const seconds = Math.round(Math.max(0, ms) / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function plays(value: unknown): string | null {
  const n = num(value);
  return n === null ? null : countLabel(n, "play");
}

function joined(parts: (string | null | undefined | false)[]): string | null {
  const kept = parts.filter((p): p is string => typeof p === "string" && p.length > 0);
  return kept.length ? kept.join(" · ") : null;
}

/**
 * A row for a node that may be hidden from the recipient: then it reads the server's label ("A recording you can't
 * access") and only `hiddenDetail`, built from what a hidden node keeps (its type, its numbers).
 */
function row(node: Json, label: string | null, detail: string | null, hiddenDetail: string | null = null): SnapshotRow {
  if (node.hidden === true) return { label: str(node.label) ?? "Something you can’t access", detail: hiddenDetail, hidden: true };
  return { label: label ?? "Untitled", detail, hidden: false };
}

function section(title: string, rows: SnapshotRow[]): SnapshotSection[] {
  return rows.length ? [{ title, rows }] : [];
}

function warningTexts(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((w) => (typeof w === "string" ? WARNING_TEXT[w] ?? null : str(obj(w)?.message) ?? (str(obj(w)?.code) ? WARNING_TEXT[String(obj(w)?.code)] ?? null : null)))
    .filter((w): w is string => Boolean(w));
}

const WARNING_TEXT: Record<string, string> = {
  paused: "Listening history was paused for part of this time.",
  imported_excluded: "Some imported history was left out.",
  unknown_durations: "Some plays don’t say how long they lasted.",
  partial: "Sonara’s history covers only part of this time.",
  aggregate_only: "Some history is imported totals without dates.",
  recent_history_incomplete: "Recent history is incomplete.",
};

// --- subjects -------------------------------------------------------------------------------------------------------

const REF_KIND: Record<string, string> = {
  album: "Album",
  artist: "Artist",
  playlist: "Playlist",
  session: "Listening session",
  era: "Listening era",
  chapter: "Life chapter",
  range: "Dates",
};

function memoryRef(ref: Json): SnapshotRow {
  const kind = str(ref.kind) ?? "";
  const gone = ref.available === false ? "No longer available" : null;
  if (kind === "track" || kind === "recording") {
    const length = num(ref.duration_ms);
    return row(ref, str(ref.title), joined([str(ref.artist), str(ref.album), length !== null ? trackLength(length) : null, gone]));
  }
  const what = REF_KIND[kind] ?? null;
  let when: string | null = null;
  if (kind === "range") when = snapshotSpan(ref.start, ref.end);
  else if (kind === "era" || kind === "chapter") when = snapshotSpan(ref.start_day, ref.end_day);
  else if (kind === "session") when = snapshotDate(ref.day);
  const label = kind === "range" ? when ?? "Dates" : str(ref.label) ?? what;
  // a session's sources are the names they had then ("Played in Sonara", an imported source's name)
  const sources = kind === "session" && Array.isArray(ref.sources) ? ref.sources.filter((s): s is string => typeof s === "string" && s.length > 0) : [];
  return row(ref, label, joined([what, kind === "range" ? null : when, str(ref.subtitle), sources.length ? `From ${sources.join(", ")}` : null, gone]));
}

function memoryModel(s: Json, title: string): Partial<SnapshotModel> {
  const date = obj(s.date);
  return {
    title: str(s.title) ?? title,
    subtitle: date ? str(date.label) ?? snapshotDate(date.text) : null,
    writtenByOwner: true,
    note: str(s.note),
    tags: Array.isArray(s.tags) ? s.tags.filter((t): t is string => typeof t === "string") : [],
    sections: section("What it refers to", arr(s.refs).map(memoryRef)),
  };
}

function named(items: unknown): SnapshotRow[] {
  return arr(items).map((i) => {
    const share = percentText(i.share) ? `${percentText(i.share)} of plays` : null;
    return row(i, str(i.label), share, share);
  });
}

function eraModel(s: Json, title: string): Partial<SnapshotModel> {
  const facts: SnapshotModel["facts"] = [];
  const p = plays(s.plays);
  if (p) facts.push({ label: "Plays", value: p });
  const ms = num(s.listened_ms);
  if (ms !== null) facts.push({ label: "Listening time", value: formatListening(ms) });
  facts.push({ label: "Found by", value: s.origin === "user" ? "Named by its owner" : "Sonara, from the listening history" });
  return {
    title: str(s.title) ?? title,
    subtitle: snapshotSpan(s.start, s.end),
    note: str(s.description),
    facts,
    sections: [
      ...section("What it was like", arr(s.summary).map((x) => row(x, str(x.text), null))),
      ...section("Top artists", named(s.top_artists)),
      ...section("Genres", named(s.genres)),
      ...section("Release decades", named(s.release_decades)),
      ...section(
        "Most played",
        arr(s.recordings).map((r) => row(r, str(r.title), joined([str(r.artist), plays(r.plays)]))),
      ),
    ],
  };
}

const COMPARE_LISTS: [string, string][] = [
  ["artists", "Artists"],
  ["genres", "Genres"],
  ["albums", "Albums"],
  ["decades", "Release decades"],
  ["version_types", "Version types"],
  ["languages", "Languages"],
  ["moods", "Moods"],
  ["recordings", "Recordings"],
];

function comparisonModel(s: Json, title: string): Partial<SnapshotModel> {
  const periods = arr(s.periods);
  const labels = periods.map((p, i) => str(p.label) ?? `Period ${i + 1}`);
  const periodRows = periods.map((p, i) => {
    const cov = obj(p.coverage);
    const state = str(cov?.state);
    const scalars = obj(p.scalars) ?? {};
    const perDay = num(scalars.plays_per_day);
    const sources = Array.isArray(cov?.sources) ? (cov?.sources as unknown[]).filter((x): x is string => typeof x === "string") : [];
    return row(p, labels[i], joined([
      snapshotSpan(p.start_day, p.end_day),
      state && isCoverageState(state) ? COVERAGE_STATE_LABELS[state] : null,
      plays(obj(p.totals)?.plays),
      perDay !== null ? `${perDay.toLocaleString("en-US", { maximumFractionDigits: 1 })} plays per covered day` : null,
      sources.length ? `From ${sources.join(", ")}` : null,
    ]));
  });
  const dims = obj(s.dimensions) ?? {};
  const lists = COMPARE_LISTS.flatMap(([key, name]) => {
    const dim = obj(dims[key]);
    if (!dim) return [];
    const rows = arr(dim.items)
      .slice(0, 8)
      .map((item) => {
        const values = arr(item.values);
        const detail = joined(values.map((v, i) => (percentText(v.share) ? `${labels[i] ?? `Period ${i + 1}`}: ${percentText(v.share)}` : null)));
        return row(item, str(item.label) ?? str(item.title) ?? (item.key === "none" ? "No version type" : str(item.key)), detail);
      });
    return section(name, rows);
  });
  return {
    title: labels.length ? labels.join(" and ") : title,
    subtitle: str(s.label) ?? "Taste comparison",
    sections: [...section("Periods", periodRows), ...lists],
    warnings: warningTexts(s.warnings),
  };
}

function entryRows(entries: unknown): SnapshotRow[] {
  return arr(entries).map((e) => row(e, str(e.title), joined([str(e.artist), str(e.album), snapshotDate(e.played_at)])));
}

function mixModel(s: Json, title: string): Partial<SnapshotModel> {
  const periods = arr(s.periods);
  const facts: SnapshotModel["facts"] = [];
  const made = snapshotDate(s.generated_at);
  if (made) facts.push({ label: "Made", value: made });
  const cov = obj(s.coverage);
  const state = str(cov?.state);
  if (state && isCoverageState(state)) facts.push({ label: "History", value: COVERAGE_STATE_LABELS[state] });
  return {
    title: str(s.name) ?? title,
    subtitle: joined(periods.map((p) => str(p.label) ?? snapshotSpan(p.start_day, p.end_day))),
    facts,
    sections: section("Recordings", entryRows(s.entries)),
    warnings: warningTexts(cov?.warnings),
  };
}

function onThisDayModel(s: Json, title: string): Partial<SnapshotModel> {
  if (Array.isArray(s.entries)) return mixModel(s, title);
  const years = arr(s.years);
  const sections = years.flatMap((y) => {
    const exact = obj(y.exact);
    const ago = num(y.years_ago);
    const heading = joined([snapshotDate(y.date) ?? String(y.year ?? ""), ago !== null ? (ago === 1 ? "1 year ago" : `${ago} years ago`) : null]) ?? "A year";
    const rows = arr(exact?.items).map((i) => row(i, str(i.title), joined([str(i.artist), str(i.album)])));
    const artists = arr(y.artists).map((a) => row(a, str(a.name), "Artist"));
    return section(heading, [...rows, ...artists]);
  });
  return { title: "On This Day", subtitle: snapshotDate(s.day), sections, warnings: warningTexts(s.warnings) };
}

function journeyModel(s: Json, title: string): Partial<SnapshotModel> {
  const facts: SnapshotModel["facts"] = [];
  const p = plays(s.plays);
  if (p) facts.push({ label: "Plays", value: p });
  const recs = num(s.recordings);
  if (recs !== null) facts.push({ label: "Recordings", value: recs.toLocaleString("en-US") });
  for (const [key, label] of [["first_known_listen", "First known listen"], ["last_known_listen", "Last known listen"]] as const) {
    const at = obj(s[key]);
    const when = snapshotDate(at?.day) ?? snapshotDate(at?.month);
    if (when) facts.push({ label, value: when });
  }
  const ms = num(s.listened_ms);
  if (ms !== null) facts.push({ label: "Listening time", value: formatListening(ms) });
  return {
    title: str(obj(s.artist)?.name) ?? title,
    subtitle: "Artist journey",
    facts,
    sections: [
      ...section("Most played", arr(s.top_recordings).map((r) => row(r, str(r.title), joined([str(r.album), plays(r.plays)])))),
      ...section("Albums", arr(s.top_albums).map((a) => row(a, str(a.title) ?? str(a.name), plays(a.plays)))),
    ],
  };
}

function rewindModel(s: Json, title: string): Partial<SnapshotModel> {
  const totals = obj(s.totals) ?? {};
  const facts: SnapshotModel["facts"] = [];
  const p = plays(totals.plays);
  if (p) facts.push({ label: "Plays", value: p });
  for (const [key, label] of [["tracks", "Tracks"], ["artists", "Artists"], ["albums", "Albums"], ["active_days", "Days with listening"]] as const) {
    const n = num(totals[key]);
    if (n !== null) facts.push({ label, value: n.toLocaleString("en-US") });
  }
  const ms = num(totals.listening_ms);
  if (ms !== null) facts.push({ label: "Listening time", value: formatListening(ms) });
  const tops: SnapshotRow[] = [];
  const what: Record<string, string> = { top_track: "Top recording", top_artist: "Top artist", top_album: "Top album", top_genre: "Top genre", top_composition: "Top song" };
  for (const card of arr(s.cards)) {
    const type = typeof card.type === "string" ? card.type : "";
    if (!what[type]) continue;
    const detail = joined([what[type], plays(card.plays)]);
    // a card the recipient can't access keeps its type and numbers (never its title)
    if (card.hidden === true) {
      tops.push(row(card, null, null, detail));
      continue;
    }
    const thing = obj(card.track) ?? obj(card.artist) ?? obj(card.album);
    const label = type === "top_genre" ? str(card.genre) : type === "top_composition" ? str(card.title) : thing ? str(thing.title) ?? str(thing.name) : null;
    if (label) tops.push(row(thing ?? card, label, detail, detail));
  }
  const personality = obj(s.personality);
  if (personality && str(personality.name)) facts.push({ label: "Listening personality", value: str(personality.name) as string });
  return {
    title: str(s.name) ?? str(s.title) ?? title,
    subtitle: str(obj(s.period)?.label) ?? snapshotSpan(obj(s.period)?.start_day, obj(s.period)?.end_day),
    facts,
    sections: section("Highlights", tops),
  };
}

/** One model for any snapshot (unknown kinds show their title only). */
export function snapshotModel(snapshot: Snapshot | null | undefined, fallbackTitle: string): SnapshotModel {
  const s = obj(snapshot) ?? {};
  const kind = str(s.kind) ?? "";
  const base: SnapshotModel = { kind, kindLabel: subjectLabel(kind), title: fallbackTitle, subtitle: null, writtenByOwner: false, note: null, tags: [], facts: [], sections: [], warnings: [] };
  const build: Record<string, (s: Json, title: string) => Partial<SnapshotModel>> = {
    memory: memoryModel,
    era: eraModel,
    comparison: comparisonModel,
    mix_snapshot: mixModel,
    on_this_day: onThisDayModel,
    artist_journey: journeyModel,
    rewind: rewindModel,
  };
  // the subject itself is hidden from the recipient (an artist journey of an artist they can't access)
  if (s.hidden === true) return { ...base, sections: section("What it’s about", [row(s, null, null)]) };
  const fn = build[kind];
  return fn ? { ...base, ...fn(s, fallbackTitle) } : base;
}

/** How many rows of a model are hidden from the recipient. */
export function hiddenRows(model: SnapshotModel): number {
  return model.sections.reduce((n, s) => n + s.rows.filter((r) => r.hidden).length, 0);
}
