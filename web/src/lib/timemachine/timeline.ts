/**
 * Sonara Time Machine (Phase 41), W1: the interactive timeline (§56.23) on top of `GET /timemachine/timeline` and
 * `GET /timemachine/periods/statistics`. Views, from coarse to fine: all years (a grid of months per year), a year (a
 * grid of days per month), a month (a calendar), a day (hours), and any dates (days, or months past two years). Each
 * view reads one bounded answer (months for the years view, days otherwise, hours for a day), so nothing reads raw
 * events for a year. Every cell carries its state in words — plays recorded, no plays recorded (a source covered the
 * time), no data (nothing covered it), history paused, left out, imported totals only — so "no data" and "silent" never
 * look or read the same. Overlays (listening eras, life chapters) and markers (milestones, memories, playlist changes,
 * recovery points) come from the API and can be turned off.
 * Not desktop-synced; no `next/*` imports.
 */
import { bucketStateText, BUCKET_STATE_LABELS } from "./coverage";
import { countLabel, formatListening } from "./format";
import { MONTH_NAMES } from "./periods";
import type { BucketState, LocalDay, Timeline, TimelineBucket, TimelineMarker } from "./types";

export type TimelineView = "years" | "year" | "month" | "day" | "range";

/** What the page shows: a view and where (`2019`, `2019-06`, `2019-06-12`; dates for `range`). */
export interface TimelinePlace {
  view: TimelineView;
  at: string | null;
  from: LocalDay | null;
  to: LocalDay | null;
}

export const MAX_YEARS = 40;
export const MAX_DAY_RANGE = 731;

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const MONTH = /^(\d{4})-(\d{2})$/;
const YEAR = /^(\d{4})$/;

const pad = (n: number) => String(n).padStart(2, "0");

export function isLocalDay(value: string | null | undefined): value is LocalDay {
  const m = value ? DAY.exec(value) : null;
  if (!m) return false;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return d.getUTCMonth() === Number(m[2]) - 1 && d.getUTCDate() === Number(m[3]);
}

export function addDays(day: LocalDay, n: number): LocalDay {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

export function daysBetween(from: LocalDay, to: LocalDay): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1;
}

export function monthEnd(year: number, month: number): LocalDay {
  return new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
}

function shiftMonth(year: number, month: number, by: number): { year: number; month: number } {
  const index = year * 12 + (month - 1) + by;
  return { year: Math.floor(index / 12), month: (index % 12) + 1 };
}

/** The place from the page's search parameters, with defaults (all years). */
export function parsePlace(params: { get(name: string): string | null }): TimelinePlace {
  const view = params.get("view");
  const at = params.get("at");
  const from = params.get("from");
  const to = params.get("to");
  if (view === "range" && isLocalDay(from) && isLocalDay(to) && from <= to) return { view, at: null, from, to };
  if (view === "day" && isLocalDay(at)) return { view, at, from: null, to: null };
  if (view === "month" && at && MONTH.test(at) && Number(at.slice(5, 7)) >= 1 && Number(at.slice(5, 7)) <= 12) return { view, at, from: null, to: null };
  if (view === "year" && at && YEAR.test(at)) return { view, at, from: null, to: null };
  return { view: "years", at: null, from: null, to: null };
}

/** The search parameters of a place (and an optional selected period). */
export function placeQuery(place: TimelinePlace, selected?: string | null): string {
  const q = new URLSearchParams();
  if (place.view !== "years") q.set("view", place.view);
  if (place.at) q.set("at", place.at);
  if (place.view === "range" && place.from && place.to) {
    q.set("from", place.from);
    q.set("to", place.to);
  }
  if (selected) q.set("period", selected);
  const text = q.toString();
  return text ? `?${text}` : "";
}

/** A day as words: "12 June 2019". */
export function dayWords(day: LocalDay): string {
  const m = DAY.exec(day);
  if (!m) return day;
  return `${Number(m[3])} ${MONTH_NAMES[Number(m[2]) - 1]} ${m[1]}`;
}

/** A month as words: "June 2019". */
export function monthWords(month: string): string {
  const m = /^(\d{4})-(\d{2})/.exec(month);
  return m ? `${MONTH_NAMES[Number(m[2]) - 1]} ${m[1]}` : month;
}

/** The view's title: "All years", "2019", "June 2019", "12 June 2019", "1 March 2019 – 30 June 2019". */
export function placeTitle(place: TimelinePlace): string {
  if (place.view === "year") return place.at ?? "";
  if (place.view === "month") return monthWords(place.at ?? "");
  if (place.view === "day") return dayWords(place.at ?? "");
  if (place.view === "range") return `${dayWords(place.from ?? "")} – ${dayWords(place.to ?? "")}`;
  return "All years";
}

/** The steps from all years down to the place (for the breadcrumb). */
export function placeTrail(place: TimelinePlace): { place: TimelinePlace; label: string }[] {
  const years: TimelinePlace = { view: "years", at: null, from: null, to: null };
  const trail = [{ place: years, label: "All years" }];
  const at = place.at ?? "";
  if (place.view === "range") return [...trail, { place, label: placeTitle(place) }];
  if (place.view === "years") return trail;
  trail.push({ place: { view: "year", at: at.slice(0, 4), from: null, to: null }, label: at.slice(0, 4) });
  if (place.view === "month" || place.view === "day") trail.push({ place: { view: "month", at: at.slice(0, 7), from: null, to: null }, label: monthWords(at.slice(0, 7)) });
  if (place.view === "day") trail.push({ place, label: dayWords(at) });
  return trail;
}

/** The place before or after (a year, a month or a day); null for views that don't step. */
export function stepPlace(place: TimelinePlace, by: -1 | 1): TimelinePlace | null {
  const at = place.at ?? "";
  if (place.view === "year") return { ...place, at: String(Number(at) + by) };
  if (place.view === "month") {
    const next = shiftMonth(Number(at.slice(0, 4)), Number(at.slice(5, 7)), by);
    return { ...place, at: `${next.year}-${pad(next.month)}` };
  }
  if (place.view === "day") return { ...place, at: addDays(at, by) };
  return null;
}

/** The first day of a place (to keep "next" from going past today). */
export function placeStart(place: TimelinePlace): LocalDay | null {
  const at = place.at ?? "";
  if (place.view === "year") return `${at}-01-01`;
  if (place.view === "month") return `${at}-01`;
  if (place.view === "day") return at;
  if (place.view === "range") return place.from;
  return null;
}

/** The period spec of the whole place, for its statistics (none for all years). */
export function placeSpec(place: TimelinePlace): string | null {
  if (place.view === "year") return `year:${place.at}`;
  if (place.view === "month") return `month:${place.at}`;
  if (place.view === "day") return `day:${place.at}`;
  if (place.view === "range" && place.from && place.to) return `range:${place.from}..${place.to}`;
  return null;
}

export interface TimelineRequest {
  zoom: "year" | "month" | "day";
  start: LocalDay;
  end: LocalDay;
}

/**
 * The one timeline request a place needs: months for all years (at most 40, the newest ending today's year) and for
 * ranges past two years, days for a year, a month or a shorter range, hours for a day.
 */
export function placeRequest(place: TimelinePlace, today: LocalDay, firstDay: LocalDay | null): TimelineRequest {
  const at = place.at ?? "";
  if (place.view === "year") return { zoom: "month", start: `${at}-01-01`, end: `${at}-12-31` };
  if (place.view === "month") return { zoom: "month", start: `${at}-01`, end: monthEnd(Number(at.slice(0, 4)), Number(at.slice(5, 7))) };
  if (place.view === "day") return { zoom: "day", start: at, end: at };
  if (place.view === "range" && place.from && place.to) {
    if (daysBetween(place.from, place.to) <= MAX_DAY_RANGE) return { zoom: "month", start: place.from, end: place.to };
    const fromMonth = `${place.from.slice(0, 7)}-01`;
    const earliest = `${Number(place.to.slice(0, 4)) - MAX_YEARS + 1}-01-01`;
    return { zoom: "year", start: fromMonth > earliest ? fromMonth : earliest, end: monthEnd(Number(place.to.slice(0, 4)), Number(place.to.slice(5, 7))) };
  }
  const last = Number(today.slice(0, 4));
  const first = Math.max(firstDay ? Number(firstDay.slice(0, 4)) : last, last - MAX_YEARS + 1);
  return { zoom: "year", start: `${first}-01-01`, end: `${last}-12-31` };
}

// --- markers ---------------------------------------------------------------------------------------------------------

export interface MarkerSource {
  /** The API's marker source (`markers=`). */
  source: string;
  /** The marker `kind` it gives. */
  kind: string;
  label: string;
  /** Spans of days drawn along the cells, rather than points. */
  overlay?: boolean;
  /** Only offered to people with this permission (the API leaves the markers out otherwise). */
  permission?: "vault.use";
  /** Shown unless the person turns it on. */
  offByDefault?: boolean;
}

export const MARKER_SOURCES: MarkerSource[] = [
  { source: "eras", kind: "era", label: "Listening eras", overlay: true },
  { source: "chapters", kind: "chapter", label: "Life chapters", overlay: true },
  { source: "milestones", kind: "milestone", label: "Milestones" },
  { source: "memories", kind: "memory", label: "Memories" },
  { source: "playlists_created", kind: "playlist_created", label: "Playlists created" },
  { source: "playlist_revisions", kind: "playlist_revision", label: "Playlist changes" },
  { source: "recovery_points", kind: "recovery_point", label: "Recovery points", permission: "vault.use", offByDefault: true },
];

export const MARKER_KIND_LABELS: Record<string, string> = Object.fromEntries(MARKER_SOURCES.map((s) => [s.kind, s.label.replace(/s$/, "")]));

export function defaultMarkerSources(canVault: boolean): string[] {
  return MARKER_SOURCES.filter((s) => !s.offByDefault && (!s.permission || canVault)).map((s) => s.source);
}

/** The `markers` parameter: the chosen sources, or a name no source has when none are chosen (an empty list asks
 * for every source). */
export function markersParam(sources: readonly string[]): string[] {
  return sources.length > 0 ? [...sources] : ["none"];
}

function isOverlay(marker: TimelineMarker): boolean {
  return MARKER_SOURCES.some((s) => s.kind === marker.kind && s.overlay) || (marker.end_day !== null && marker.end_day !== marker.day);
}

/** Markers that span days (eras, chapters, ranged memories) and those on one day. */
export function splitMarkers(markers: readonly TimelineMarker[]): { overlays: TimelineMarker[]; points: TimelineMarker[] } {
  const overlays: TimelineMarker[] = [];
  const points: TimelineMarker[] = [];
  for (const m of markers) (isOverlay(m) ? overlays : points).push(m);
  return { overlays, points };
}

/** "Listening era: Synthwave era, March 2016 – September 2017". */
export function markerText(marker: TimelineMarker): string {
  const kind = MARKER_KIND_LABELS[marker.kind] ?? marker.kind.replace(/_/g, " ");
  const when = marker.end_day && marker.end_day !== marker.day ? `${dayWords(marker.day)} – ${dayWords(marker.end_day)}` : dayWords(marker.day);
  const count = marker.count && marker.count > 1 && !/^\d/.test(marker.label) ? ` (${marker.count})` : "";
  return `${kind}: ${marker.label}${count}, ${when}`;
}

// --- grids -----------------------------------------------------------------------------------------------------------

export interface GridCell {
  /** Unique in the grid; also the period spec the cell selects. */
  key: string;
  spec: string;
  start: LocalDay;
  end: LocalDay;
  /** What the cell shows (a day number, a month's initial, an hour). */
  text: string;
  /** The cell's name: when, plays, state and markers. */
  label: string;
  /** The period in words ("12 June 2019"). */
  name: string;
  plays: number;
  listened_ms: number;
  unknown_duration: number;
  state: BucketState;
  silent_sources: string[];
  /** 0 (none) to 4 (the busiest in the view). */
  level: number;
  points: TimelineMarker[];
  overlays: TimelineMarker[];
  /** A finer view the cell opens, if any. */
  opens: TimelinePlace | null;
}

export interface GridRow {
  key: string;
  /** The row header's text ("2019", "June"). */
  header: string;
  /** The period the header selects (a year, a month), if any. */
  headerSpec: string | null;
  headerOpens: TimelinePlace | null;
  /** The row's total plays, for the header's name. */
  plays: number;
  cells: (GridCell | null)[];
}

export interface Grid {
  label: string;
  columns: string[];
  /** Column names for assistive technology when the visible ones are short. */
  columnNames: string[];
  rows: GridRow[];
}

/** Activity level 1–4 for `plays` against the view's busiest cell (square root, so quiet days still show). */
export function level(plays: number, max: number): number {
  if (plays <= 0 || max <= 0) return 0;
  return Math.min(4, Math.max(1, Math.ceil(4 * Math.sqrt(plays / max))));
}

function playsText(b: Pick<TimelineBucket, "plays" | "listened_ms" | "unknown_duration">): string {
  if (b.plays <= 0) return "";
  const time = b.listened_ms > 0 ? `, ${formatListening(b.listened_ms)}` : "";
  return `${countLabel(b.plays, "play")}${time}`;
}

/** A cell's name: "12 June 2019: 14 plays, 47 min. 1 marker: Milestone: …". */
export function cellLabel(name: string, b: Pick<TimelineBucket, "plays" | "listened_ms" | "unknown_duration" | "state" | "silent_sources">, points: readonly TimelineMarker[], overlays: readonly TimelineMarker[]): string {
  const what = b.state === "activity" ? playsText(b) || BUCKET_STATE_LABELS.activity : bucketStateText(b.state, b.silent_sources).replace(/\.$/, "");
  const parts = [`${name}: ${what}.`];
  if (overlays.length) parts.push(overlays.map((o) => `${MARKER_KIND_LABELS[o.kind] ?? o.kind}: ${o.label}.`).join(" "));
  if (points.length) parts.push(`${countLabel(points.length, "marker")}: ${points.map((p) => p.label).join("; ")}.`);
  return parts.join(" ");
}

function within(marker: TimelineMarker, start: LocalDay, end: LocalDay): boolean {
  const last = marker.end_day ?? marker.day;
  return marker.day <= end && last >= start;
}

function makeCell(
  b: TimelineBucket,
  opts: { key: string; spec: string; text: string; name: string; max: number; markers: { overlays: TimelineMarker[]; points: TimelineMarker[] }; opens: TimelinePlace | null },
): GridCell {
  const points = opts.markers.points.filter((m) => m.day >= b.start && m.day <= b.end);
  const overlays = opts.markers.overlays.filter((m) => within(m, b.start, b.end));
  return {
    key: opts.key,
    spec: opts.spec,
    start: b.start,
    end: b.end,
    text: opts.text,
    name: opts.name,
    label: cellLabel(opts.name, b, points, overlays),
    plays: b.plays,
    listened_ms: b.listened_ms,
    unknown_duration: b.unknown_duration,
    state: b.state,
    silent_sources: b.silent_sources ?? [],
    level: b.state === "activity" ? level(b.plays, opts.max) : 0,
    points,
    overlays,
    opens: opts.opens,
  };
}

const MONTH_INITIALS = MONTH_NAMES.map((m) => m.slice(0, 3));

/** All years, or a range past two years: a row per year (newest first), a cell per month up to today. */
export function monthGrid(timeline: Pick<Timeline, "buckets" | "markers">, today: LocalDay, label: string): Grid {
  const markers = splitMarkers(timeline.markers ?? []);
  const shown = timeline.buckets.filter((b) => b.start <= today);
  const max = Math.max(0, ...shown.map((b) => b.plays));
  const byYear = new Map<number, (GridCell | null)[]>();
  for (const b of shown) {
    const year = Number(b.start.slice(0, 4));
    const month = Number(b.start.slice(5, 7));
    const key = `month:${b.start.slice(0, 7)}`;
    const cells = byYear.get(year) ?? Array.from({ length: 12 }, () => null);
    cells[month - 1] = makeCell(b, { key, spec: key, text: MONTH_INITIALS[month - 1], name: monthWords(b.start), max, markers, opens: { view: "month", at: b.start.slice(0, 7), from: null, to: null } });
    byYear.set(year, cells);
  }
  const rows = [...byYear.entries()]
    .sort((a, b) => b[0] - a[0])
    .map(([year, cells]) => ({
      key: String(year),
      header: String(year),
      headerSpec: `year:${year}`,
      headerOpens: { view: "year" as const, at: String(year), from: null, to: null },
      plays: cells.reduce((n, c) => n + (c?.plays ?? 0), 0),
      cells,
    }));
  return { label, columns: MONTH_INITIALS, columnNames: MONTH_NAMES, rows };
}

/** A year or a range up to two years: a row per month, a cell per day of the month (1–31) inside the range and up to today. */
export function dayGrid(timeline: Pick<Timeline, "buckets" | "markers">, today: LocalDay, label: string): Grid {
  const markers = splitMarkers(timeline.markers ?? []);
  const shown = timeline.buckets.filter((b) => b.start <= today);
  const max = Math.max(0, ...shown.map((b) => b.plays));
  const byMonth = new Map<string, (GridCell | null)[]>();
  for (const b of shown) {
    const month = b.start.slice(0, 7);
    const date = Number(b.start.slice(8, 10));
    const key = `day:${b.start}`;
    const cells = byMonth.get(month) ?? Array.from({ length: 31 }, () => null);
    cells[date - 1] = makeCell(b, { key, spec: key, text: String(date), name: dayWords(b.start), max, markers, opens: { view: "day", at: b.start, from: null, to: null } });
    byMonth.set(month, cells);
  }
  const rows = [...byMonth.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([month, cells]) => {
      const year = month.slice(0, 4);
      const name = MONTH_NAMES[Number(month.slice(5, 7)) - 1];
      const multiYear = new Set([...byMonth.keys()].map((k) => k.slice(0, 4))).size > 1;
      return {
        key: month,
        header: multiYear ? `${name.slice(0, 3)} ${year}` : name,
        headerSpec: `month:${month}`,
        headerOpens: { view: "month" as const, at: month, from: null, to: null },
        plays: cells.reduce((n, c) => n + (c?.plays ?? 0), 0),
        cells,
      };
    });
  const columns = Array.from({ length: 31 }, (_, i) => String(i + 1));
  return { label, columns, columnNames: columns.map((c) => `Day ${c}`), rows };
}

export const WEEKDAYS_MONDAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
export const WEEKDAYS_SUNDAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const WEEKDAY_NAMES: Record<string, string> = { Mon: "Monday", Tue: "Tuesday", Wed: "Wednesday", Thu: "Thursday", Fri: "Friday", Sat: "Saturday", Sun: "Sunday" };

/** A month as a calendar: a row per week (starting Monday or Sunday), a cell per day of the month up to today. */
export function calendarGrid(timeline: Pick<Timeline, "buckets" | "markers">, month: string, today: LocalDay, weekStarts: "monday" | "sunday", label: string): Grid {
  const markers = splitMarkers(timeline.markers ?? []);
  const buckets = new Map(timeline.buckets.map((b) => [b.start, b]));
  const shown = timeline.buckets.filter((b) => b.start <= today);
  const max = Math.max(0, ...shown.map((b) => b.plays));
  const year = Number(month.slice(0, 4));
  const m = Number(month.slice(5, 7));
  const last = Number(monthEnd(year, m).slice(8, 10));
  const firstWeekday = new Date(Date.UTC(year, m - 1, 1)).getUTCDay(); // 0 Sunday
  const offset = weekStarts === "monday" ? (firstWeekday + 6) % 7 : firstWeekday;
  const rows: GridRow[] = [];
  let cells: (GridCell | null)[] = Array.from({ length: offset }, () => null);
  const flush = () => {
    while (cells.length < 7) cells.push(null);
    const first = cells.find((c) => c !== null);
    rows.push({ key: `week-${rows.length}`, header: first ? `Week of ${dayWords(first.start)}` : "", headerSpec: null, headerOpens: null, plays: cells.reduce((n, c) => n + (c?.plays ?? 0), 0), cells });
    cells = [];
  };
  for (let d = 1; d <= last; d++) {
    const day = `${month}-${pad(d)}`;
    const b = buckets.get(day);
    cells.push(
      b && day <= today
        ? makeCell(b, { key: `day:${day}`, spec: `day:${day}`, text: String(d), name: dayWords(day), max, markers, opens: { view: "day", at: day, from: null, to: null } })
        : null,
    );
    if (cells.length === 7) flush();
  }
  if (cells.length) flush();
  const columns = weekStarts === "monday" ? WEEKDAYS_MONDAY : WEEKDAYS_SUNDAY;
  return { label, columns, columnNames: columns.map((c) => WEEKDAY_NAMES[c]), rows: rows.filter((r) => r.cells.some((c) => c !== null)) };
}

/** A day: four rows of six hours. The hour cells select the day (statistics are per day). */
export function hourGrid(timeline: Pick<Timeline, "buckets" | "markers">, day: LocalDay, label: string): Grid {
  const markers = splitMarkers(timeline.markers ?? []);
  const max = Math.max(0, ...timeline.buckets.map((b) => b.plays));
  const hours = timeline.buckets.filter((b) => b.start === day);
  const rows: GridRow[] = [];
  for (let r = 0; r < 4; r++) {
    const cells: (GridCell | null)[] = [];
    for (let c = 0; c < 6; c++) {
      const hour = r * 6 + c;
      const b = hours.find((x) => (x as TimelineBucket & { hour?: number }).hour === hour) ?? hours[hour];
      const text = `${pad(hour)}:00`;
      cells.push(
        b
          ? makeCell(b, { key: `hour:${day}T${pad(hour)}`, spec: `day:${day}`, text, name: `${text}–${pad(hour)}:59, ${dayWords(day)}`, max, markers: { overlays: markers.overlays, points: [] }, opens: null })
          : null,
      );
    }
    rows.push({ key: `hours-${r}`, header: `${pad(r * 6)}:00–${pad(r * 6 + 5)}:59`, headerSpec: null, headerOpens: null, plays: cells.reduce((n, c) => n + (c?.plays ?? 0), 0), cells });
  }
  const columns = Array.from({ length: 6 }, (_, i) => `+${i} h`);
  return { label, columns, columnNames: columns.map((_, i) => `Hour ${i + 1} of the row`), rows };
}

/** Every cell of a grid in reading order. */
export function gridCells(grid: Grid): GridCell[] {
  return grid.rows.flatMap((r) => r.cells.filter((c): c is GridCell => c !== null));
}

/** Where focus goes from row `r`, column `c` for a key (arrows, Home, End, with Ctrl for the grid's ends), or null. */
export function moveInGrid(grid: Grid, r: number, c: number, key: string, ctrl = false): { r: number; c: number } | null {
  const rows = grid.rows;
  const at = (rr: number, cc: number) => rows[rr]?.cells[cc] ?? null;
  const firstIn = (rr: number) => rows[rr].cells.findIndex((x) => x !== null);
  const lastIn = (rr: number) => {
    for (let cc = rows[rr].cells.length - 1; cc >= 0; cc--) if (rows[rr].cells[cc]) return cc;
    return -1;
  };
  const nearestIn = (rr: number, cc: number) => {
    for (let d = 0; d < rows[rr].cells.length; d++) {
      if (at(rr, cc - d)) return cc - d;
      if (at(rr, cc + d)) return cc + d;
    }
    return -1;
  };
  switch (key) {
    case "ArrowRight": {
      for (let cc = c + 1; cc < rows[r].cells.length; cc++) if (at(r, cc)) return { r, c: cc };
      for (let rr = r + 1; rr < rows.length; rr++) if (firstIn(rr) >= 0) return { r: rr, c: firstIn(rr) };
      return { r, c };
    }
    case "ArrowLeft": {
      for (let cc = c - 1; cc >= 0; cc--) if (at(r, cc)) return { r, c: cc };
      for (let rr = r - 1; rr >= 0; rr--) if (lastIn(rr) >= 0) return { r: rr, c: lastIn(rr) };
      return { r, c };
    }
    case "ArrowDown": {
      for (let rr = r + 1; rr < rows.length; rr++) {
        const cc = nearestIn(rr, c);
        if (cc >= 0) return { r: rr, c: cc };
      }
      return { r, c };
    }
    case "ArrowUp": {
      for (let rr = r - 1; rr >= 0; rr--) {
        const cc = nearestIn(rr, c);
        if (cc >= 0) return { r: rr, c: cc };
      }
      return { r, c };
    }
    case "Home": {
      if (ctrl) {
        for (let rr = 0; rr < rows.length; rr++) if (firstIn(rr) >= 0) return { r: rr, c: firstIn(rr) };
        return { r, c };
      }
      return { r, c: Math.max(0, firstIn(r)) };
    }
    case "End": {
      if (ctrl) {
        for (let rr = rows.length - 1; rr >= 0; rr--) if (lastIn(rr) >= 0) return { r: rr, c: lastIn(rr) };
        return { r, c };
      }
      return { r, c: Math.max(0, lastIn(r)) };
    }
    default:
      return null;
  }
}

/** The position of the cell with `key`, or of the first cell. */
export function findCell(grid: Grid, key: string | null): { r: number; c: number } | null {
  let first: { r: number; c: number } | null = null;
  for (let r = 0; r < grid.rows.length; r++) {
    for (let c = 0; c < grid.rows[r].cells.length; c++) {
      const cell = grid.rows[r].cells[c];
      if (!cell) continue;
      if (!first) first = { r, c };
      if (key && cell.key === key) return { r, c };
    }
  }
  return first;
}

/** The cell a period spec selects (a day selects its hour-less cell; a month its cell in the years view). */
export function cellForSpec(grid: Grid, spec: string | null): GridCell | null {
  if (!spec) return null;
  return gridCells(grid).find((c) => c.key === spec) ?? null;
}

/** The timeline place a period spec belongs to (for links into the timeline). */
export function placeForSpec(spec: string): TimelinePlace | null {
  const [kind, value] = [spec.slice(0, spec.indexOf(":")), spec.slice(spec.indexOf(":") + 1)];
  if (kind === "year" && YEAR.test(value)) return { view: "year", at: value, from: null, to: null };
  if (kind === "month" && MONTH.test(value)) return { view: "month", at: value, from: null, to: null };
  if (kind === "day" && isLocalDay(value)) return { view: "day", at: value, from: null, to: null };
  if (kind === "range") {
    const [from, to] = value.split("..");
    if (isLocalDay(from) && isLocalDay(to) && from <= to) return { view: "range", at: null, from, to };
  }
  return null;
}

/** The date for On This Day that shows `day`'s calendar date in the years before today (this year's, or last year's
 * when it hasn't come yet). */
export function onThisDayDate(day: LocalDay, today: LocalDay): LocalDay {
  const year = Number(today.slice(0, 4));
  const md = day.slice(5);
  const leap = (y: number) => (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  const make = (y: number) => `${y}-${md === "02-29" && !leap(y) ? "02-28" : md}`;
  const candidate = make(year);
  return candidate <= today ? candidate : make(year - 1);
}

/** The state words used in the legend and the table. */
export const STATE_ORDER: BucketState[] = ["activity", "silent", "no_data", "paused", "excluded", "aggregate_only"];

export { BUCKET_STATE_LABELS };
