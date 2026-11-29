import type { CompilationChapter, CompilationChapterIn } from "@/lib/api/types";

// --- times ------------------------------------------------------------------------------------------------------------

/**
 * Reads a time typed by a person: `m:ss`, `h:mm:ss`, either with a fraction (`m:ss.mmm`), or plain seconds
 * (`75`, `75.5`). Returns milliseconds, or null when it isn't a time.
 */
export function parseTime(text: string): number | null {
  const value = text.trim();
  if (!value) return null;
  const m = value.match(/^(?:(\d+):)?(?:(\d+):)?(\d+)(?:[.,](\d{1,3}))?$/);
  if (!m) return null;
  const [, a, b, c, frac] = m;
  let hours = 0;
  let minutes = 0;
  const seconds = Number(c);
  if (a !== undefined && b !== undefined) {
    hours = Number(a);
    minutes = Number(b);
    if (minutes >= 60) return null;
  } else if (a !== undefined) {
    minutes = Number(a);
  }
  if ((a !== undefined || b !== undefined) && seconds >= 60) return null;
  const ms = frac ? Number(frac.padEnd(3, "0")) : 0;
  return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms;
}

/** 62500 → "1:02.5", 3_755_000 → "1:02:35". Fractions only when there are any. */
export function formatTime(ms: number): string {
  const safe = Math.max(0, Math.round(ms));
  const total = Math.floor(safe / 1000);
  const frac = safe % 1000;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  const base = h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  return frac ? `${base}.${String(frac).padStart(3, "0").replace(/0+$/, "")}` : base;
}

/** "3 min 42 s" style length for screen readers and summaries. */
export function spokenLength(ms: number): string {
  const total = Math.round(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return [h ? `${h} h` : null, m ? `${m} min` : null, `${s} s`].filter(Boolean).join(" ");
}

// --- chapters on the timeline -----------------------------------------------------------------------------------------

/** The shortest chapter the editor lets you make. */
export const MIN_CHAPTER_MS = 1000;

export interface DraftChapter extends CompilationChapterIn {
  /** Stable key for React and for keeping a row's identity while times change. */
  key: string;
  status?: string;
  track_id?: string | null;
  error?: string | null;
}

let counter = 0;
export function newKey(): string {
  counter += 1;
  return `c${Date.now().toString(36)}${counter}`;
}

export function toDrafts(chapters: CompilationChapter[]): DraftChapter[] {
  return [...chapters]
    .sort((a, b) => a.position - b.position || a.start_ms - b.start_ms)
    .map((c) => ({ key: c.id, start_ms: c.start_ms, end_ms: c.end_ms, title: c.title, artist: c.artist, album: c.album, excluded: c.excluded, uncertain: c.uncertain, status: c.status, track_id: c.track_id, error: c.error }));
}

/** What PUT …/chapters takes. */
export function toPayload(chapters: DraftChapter[]): CompilationChapterIn[] {
  return chapters.map((c) => ({ start_ms: Math.round(c.start_ms), end_ms: Math.round(c.end_ms), title: c.title?.trim() || null, artist: c.artist?.trim() || null, album: c.album?.trim() || null, excluded: c.excluded, uncertain: c.uncertain }));
}

/** Snaps a dragged time: whole seconds, or tenths with Shift. */
export function snap(ms: number, fine: boolean): number {
  const step = fine ? 100 : 1000;
  return Math.round(ms / step) * step;
}

export interface Marker {
  ms: number;
  /** The chapter edges this marker moves (two when chapters touch). */
  refs: { index: number; edge: "start" | "end" }[];
}

/** Boundary markers: each start and end, merged where one chapter ends exactly where the next starts. */
export function markersOf(chapters: DraftChapter[]): Marker[] {
  const out: Marker[] = [];
  chapters.forEach((c, index) => {
    const last = out[out.length - 1];
    if (last && Math.abs(last.ms - c.start_ms) < 1 && last.refs.some((r) => r.edge === "end" && r.index === index - 1)) last.refs.push({ index, edge: "start" });
    else out.push({ ms: c.start_ms, refs: [{ index, edge: "start" }] });
    out.push({ ms: c.end_ms, refs: [{ index, edge: "end" }] });
  });
  return out;
}

/** How far a marker may move without making a chapter shorter than the minimum or overlapping a neighbour. */
export function markerBounds(chapters: DraftChapter[], marker: Marker, durationMs: number): { min: number; max: number } {
  let min = 0;
  let max = durationMs;
  const moves = (index: number, edge: "start" | "end") => marker.refs.some((r) => r.index === index && r.edge === edge);
  for (const { index, edge } of marker.refs) {
    const c = chapters[index];
    if (edge === "start") {
      const prev = chapters[index - 1];
      if (prev) min = Math.max(min, moves(index - 1, "end") ? prev.start_ms + MIN_CHAPTER_MS : prev.end_ms);
      max = Math.min(max, c.end_ms - MIN_CHAPTER_MS);
    } else {
      const next = chapters[index + 1];
      min = Math.max(min, c.start_ms + MIN_CHAPTER_MS);
      if (next) max = Math.min(max, moves(index + 1, "start") ? next.end_ms - MIN_CHAPTER_MS : next.start_ms);
    }
  }
  return { min, max: Math.max(min, max) };
}

/** Moves a marker (and the edges it holds) to `ms`, kept within its bounds. */
export function moveMarker(chapters: DraftChapter[], marker: Marker, ms: number, durationMs: number): DraftChapter[] {
  const { min, max } = markerBounds(chapters, marker, durationMs);
  const at = Math.min(max, Math.max(min, Math.round(ms)));
  return chapters.map((c, i) => {
    const refs = marker.refs.filter((r) => r.index === i);
    if (refs.length === 0) return c;
    let next = c;
    for (const r of refs) next = r.edge === "start" ? { ...next, start_ms: at, uncertain: false } : { ...next, end_ms: at, uncertain: false };
    return next;
  });
}

/** Keyboard nudges for a focused marker: arrows ±1 s, Shift ±0.1 s, Page Up/Down ±10 s. */
export function nudgeFor(key: string, shift: boolean): number | null {
  if (key === "ArrowLeft" || key === "ArrowDown") return shift ? -100 : -1000;
  if (key === "ArrowRight" || key === "ArrowUp") return shift ? 100 : 1000;
  if (key === "PageDown") return -10_000;
  if (key === "PageUp") return 10_000;
  return null;
}

export function chapterAt(chapters: DraftChapter[], ms: number): number {
  return chapters.findIndex((c) => ms >= c.start_ms && ms < c.end_ms);
}

const blank = (start_ms: number, end_ms: number): DraftChapter => ({ key: newKey(), start_ms, end_ms, title: null, artist: null, album: null, excluded: false, uncertain: false });

/** Splits chapter `index` at `ms` (both halves at least the minimum). Unchanged when it can't. */
export function splitAt(chapters: DraftChapter[], index: number, ms: number): DraftChapter[] {
  const c = chapters[index];
  const at = Math.round(ms);
  if (!c || at < c.start_ms + MIN_CHAPTER_MS || at > c.end_ms - MIN_CHAPTER_MS) return chapters;
  const second = { ...blank(at, c.end_ms), artist: c.artist, album: c.album, excluded: c.excluded };
  return [...chapters.slice(0, index), { ...c, end_ms: at, status: undefined }, second, ...chapters.slice(index + 1)];
}

/** Joins chapter `index` with the next one; the first keeps its title and details. */
export function mergeWithNext(chapters: DraftChapter[], index: number): DraftChapter[] {
  const c = chapters[index];
  const next = chapters[index + 1];
  if (!c || !next) return chapters;
  return [...chapters.slice(0, index), { ...c, end_ms: next.end_ms, uncertain: c.uncertain || next.uncertain }, ...chapters.slice(index + 2)];
}

/** A marker at `ms`: splits the chapter there, or starts a new chapter in a gap (up to the next one or the end). */
export function addMarkerAt(chapters: DraftChapter[], ms: number, durationMs: number): DraftChapter[] {
  const at = Math.min(Math.max(0, Math.round(ms)), durationMs);
  const inside = chapterAt(chapters, at);
  if (inside >= 0) return splitAt(chapters, inside, at);
  const nextIndex = chapters.findIndex((c) => c.start_ms > at);
  const end = nextIndex >= 0 ? chapters[nextIndex].start_ms : durationMs;
  if (end - at < MIN_CHAPTER_MS) return chapters;
  const item = blank(at, end);
  return nextIndex >= 0 ? [...chapters.slice(0, nextIndex), item, ...chapters.slice(nextIndex)] : [...chapters, item];
}

/** Sets one edge from a typed time, then keeps the list in order and within the recording. */
export function setTime(chapters: DraftChapter[], index: number, edge: "start" | "end", ms: number, durationMs: number): DraftChapter[] {
  const at = Math.min(Math.max(0, Math.round(ms)), durationMs);
  const next = chapters.map((c, i) => (i === index ? { ...c, [edge === "start" ? "start_ms" : "end_ms"]: at, uncertain: false } : c));
  return [...next].sort((a, b) => a.start_ms - b.start_ms);
}

/** Problems the server would refuse, per chapter index, so they can be shown before saving. */
export function chapterProblems(chapters: DraftChapter[], durationMs: number | null): Record<number, string> {
  const out: Record<number, string> = {};
  chapters.forEach((c, i) => {
    if (c.end_ms <= c.start_ms) out[i] = "Ends before it starts.";
    else if (durationMs && c.end_ms > durationMs) out[i] = "Goes past the end of the recording.";
    else if (i > 0 && c.start_ms < chapters[i - 1].end_ms) out[i] = "Overlaps the chapter before.";
  });
  return out;
}

/** Field errors from the server (`chapters.3.start_ms`) by row and field. */
export function chapterFieldErrors(fields: Record<string, string[]>): Record<number, Record<string, string>> {
  const out: Record<number, Record<string, string>> = {};
  for (const [path, messages] of Object.entries(fields)) {
    const m = path.match(/^chapters\.(\d+)\.?(\w+)?$/);
    if (!m) continue;
    const row = Number(m[1]);
    out[row] = { ...(out[row] ?? {}), [m[2] ?? "row"]: messages[0] ?? "Check this." };
  }
  return out;
}

// --- processing ---------------------------------------------------------------------------------------------------------

export type ProcessMode = "virtual" | "split";
export type OriginalChoice = "keep" | "archive" | "remove";

export interface ProcessContext {
  canManageLibrary: boolean;
  /** The source's file was downloaded by this import itself (`source.removable`): only then may it be removed. */
  removable: boolean;
  /** FFmpeg is installed on the server (unknown: assume it is; the server says so when it isn't). */
  ffmpeg?: boolean;
}

/** Which choices the process dialog offers, and why the others are off. */
export function processRules(mode: ProcessMode, ctx: ProcessContext) {
  const split = !ctx.canManageLibrary
    ? { allowed: false, reason: "Needs permission to manage the library." }
    : ctx.ffmpeg === false
      ? { allowed: false, reason: "FFmpeg isn’t installed on the server." }
      : { allowed: true, reason: null };
  const original: Record<OriginalChoice, { allowed: boolean; reason: string | null }> = {
    keep: { allowed: true, reason: null },
    archive:
      mode === "virtual"
        ? { allowed: false, reason: "Virtual tracks play the original, so it’s kept." }
        : !ctx.canManageLibrary
          ? { allowed: false, reason: "Needs permission to manage the library." }
          : { allowed: true, reason: null },
    remove:
      mode === "virtual"
        ? { allowed: false, reason: "Virtual tracks play the original, so it’s kept." }
        : !ctx.removable
          ? { allowed: false, reason: "Only a recording downloaded for this import can be removed; this one was already in your library." }
          : { allowed: true, reason: null },
  };
  return { split, original };
}

/** Puts the choices back within the rules (switching to virtual keeps the original; split without permission isn't possible). */
export function fixChoices(mode: ProcessMode, original: OriginalChoice, ctx: ProcessContext): { mode: ProcessMode; original: OriginalChoice } {
  const m: ProcessMode = mode === "split" && !processRules("split", ctx).split.allowed ? "virtual" : mode;
  const rules = processRules(m, ctx);
  return { mode: m, original: rules.original[original].allowed ? original : "keep" };
}

/** Where the process dialog starts: the server's default way to make tracks, when this person can use it. */
export function initialMode(defaultMode: ProcessMode | undefined, ctx: ProcessContext): ProcessMode {
  return fixChoices(defaultMode ?? "virtual", "keep", ctx).mode;
}

/** Lines that are only lengths ("3:42", or "3:42, 4:05"): sent as durations. Anything else is a tracklist. */
export function bareLengths(text: string): number[] | null {
  const parts = text
    .split(/\n|,/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (parts.length === 0) return null;
  const values = parts.map(parseTime);
  return values.every((v): v is number => v !== null && v > 0) ? values : null;
}

/** What the report says happened to the original, and whether it differs from what was asked. */
export function originalOutcome(report: { original?: string; original_requested?: string; verified?: boolean }): { text: string | null; kept: boolean } {
  if (!report.original) return { text: null, kept: false };
  const kept = Boolean(report.original_requested && report.original_requested !== "keep" && report.original.startsWith("kept"));
  return { text: report.original, kept };
}

export const STATUS_LABELS: Record<string, string> = { draft: "Draft", processing: "Processing", completed: "Completed", failed: "Failed", cancelled: "Cancelled" };
export const CHAPTER_STATUS_LABELS: Record<string, string> = { pending: "Waiting", done: "Done", duplicate: "Already in library", failed: "Failed", skipped: "Skipped" };
export const ORIGIN_LABELS: Record<string, string> = {
  manual: "edited here",
  chapters: "the file’s chapters",
  cue: "a CUE sheet",
  description: "the link’s description",
  tracklist: "a pasted tracklist",
  json: "a JSON chapter file",
  silence: "detected silences",
  transitions: "changes in the sound",
  provider: "a tracklist provider",
  album: "an album’s track lengths",
  durations: "pasted lengths",
};
