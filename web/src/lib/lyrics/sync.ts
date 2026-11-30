// The lyrics sync editor's document: lines and words with the times someone marked while the song played.
// Times are in ms of song time (what the player's position says), before the lyrics offset.

import type { Lyrics } from "@/lib/api/types";
import { splitWords, wordsOf } from "@/lib/player/lyrics";

export interface SyncWord {
  /** With the space after it, so a line's words join into its text. */
  text: string;
  start: number | null;
  end: number | null;
}

export interface SyncLine {
  text: string;
  start: number | null;
  words: SyncWord[];
}

/** Lines: one press per line. Words: one per word (and, holding, the end too). */
export type SyncMode = "lines" | "words";
/** Hold: press when a word starts, let go when it ends. Tap: press at each start; a word ends where the next starts. */
export type MarkStyle = "hold" | "tap";

/** The next thing to mark: a line (lines mode) or a word of a line. Past the end when everything is marked. */
export interface Cursor {
  line: number;
  word: number;
}

export interface SyncDoc {
  lines: SyncLine[];
}

const MAX_LINES = 2000;
const MAX_LINE_CHARS = 500;
/** A word that ends this close to the next one's start just runs into it (no closing timestamp). */
const JOIN_MS = 30;

function wordsFor(text: string): SyncWord[] {
  return splitWords(text).map((w) => ({ text: w, start: null, end: null }));
}

/** A document from lyrics text: one line per non-empty line, nothing marked yet. */
export function docFromText(text: string): SyncDoc {
  const lines = text
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((l) => l.replace(/\s+/g, " ").trim().slice(0, MAX_LINE_CHARS))
    .filter(Boolean)
    .slice(0, MAX_LINES);
  return { lines: lines.map((t) => ({ text: t, start: null, words: wordsFor(t) })) };
}

/** The text a document was made from (one line each). */
export function docText(doc: SyncDoc): string {
  return doc.lines.map((l) => l.text).join("\n");
}

/**
 * A document from stored lyrics, keeping their timings (line and word) so syncing can pick up where they are. The
 * track's timing correction is built in: saving replaces the lyrics and resets it, so nothing moves.
 */
export function docFromLyrics(lyrics: Lyrics | undefined): SyncDoc {
  if (lyrics?.synced && lyrics.lines.length) {
    const shift = lyrics.offset_ms ?? 0;
    const at = (ms: number) => Math.max(0, ms + shift);
    const lines = lyrics.lines.filter((l) => l.text.trim()).slice(0, MAX_LINES);
    return {
      lines: lines.map((l) => {
        const own = wordsOf(l);
        return {
          text: l.text,
          start: at(l.time_ms),
          words: own.length ? own.map((w) => ({ text: w.text, start: at(w.time_ms), end: w.end_ms === null ? null : at(w.end_ms) })) : wordsFor(l.text),
        };
      }),
    };
  }
  return docFromText(lyrics?.plain ?? "");
}

/** Keep the times of lines whose text didn't change when the text is edited (matched in order). */
export function retext(doc: SyncDoc, text: string): SyncDoc {
  const fresh = docFromText(text);
  let from = 0;
  for (const line of fresh.lines) {
    const at = doc.lines.findIndex((old, i) => i >= from && old.text === line.text);
    if (at >= 0) {
      Object.assign(line, structuredClone(doc.lines[at]));
      from = at + 1;
    }
  }
  return fresh;
}

export function isDone(doc: SyncDoc, cursor: Cursor): boolean {
  return cursor.line >= doc.lines.length;
}

/** Where marking starts: the first line (lines mode) or word (words mode) without a time. */
export function firstUnmarked(doc: SyncDoc, mode: SyncMode): Cursor {
  for (let i = 0; i < doc.lines.length; i++) {
    const line = doc.lines[i];
    if (mode === "lines") {
      if (line.start === null) return { line: i, word: 0 };
    } else {
      const w = line.words.findIndex((x) => x.start === null);
      if (w >= 0) return { line: i, word: w };
    }
  }
  return { line: doc.lines.length, word: 0 };
}

function advance(doc: SyncDoc, cursor: Cursor, mode: SyncMode): Cursor {
  if (mode === "lines") return { line: cursor.line + 1, word: 0 };
  const words = doc.lines[cursor.line]?.words.length ?? 0;
  return cursor.word + 1 < words ? { line: cursor.line, word: cursor.word + 1 } : { line: cursor.line + 1, word: 0 };
}

function previousWord(doc: SyncDoc, cursor: Cursor): SyncWord | null {
  if (cursor.word > 0) return doc.lines[cursor.line].words[cursor.word - 1];
  return null; // a line's first word doesn't end the previous line's last word: there may be a pause between lines
}

/**
 * Mark the cursor's line or word as starting at `t` and move on. Tapping also ends the word before (same line).
 * Returns the new document and cursor; the document passed in isn't changed.
 */
export function markStart(doc: SyncDoc, cursor: Cursor, t: number, mode: SyncMode, style: MarkStyle): { doc: SyncDoc; cursor: Cursor } {
  if (isDone(doc, cursor)) return { doc, cursor };
  const next = structuredClone(doc);
  const time = Math.max(0, Math.round(t));
  const line = next.lines[cursor.line];
  if (mode === "lines") {
    line.start = time;
  } else {
    const word = line.words[cursor.word];
    if (!word) return { doc, cursor: advance(doc, cursor, mode) };
    word.start = time;
    word.end = null;
    if (cursor.word === 0) line.start = time;
    const before = previousWord(next, cursor);
    if (style === "tap" && before && before.end === null) before.end = time;
  }
  return { doc: next, cursor: advance(next, cursor, mode) };
}

/** Holding: the word marked last ends at `t` (the key or button was let go). */
export function markEnd(doc: SyncDoc, at: Cursor, t: number): SyncDoc {
  const word = doc.lines[at.line]?.words[at.word];
  if (!word || word.start === null) return doc;
  const next = structuredClone(doc);
  next.lines[at.line].words[at.word].end = Math.max(word.start + 1, Math.round(t));
  return next;
}

/** Forget the times from a line on (to sync again from there); returns the cursor to resume at. */
export function clearFrom(doc: SyncDoc, line: number): { doc: SyncDoc; cursor: Cursor } {
  const next = structuredClone(doc);
  for (let i = line; i < next.lines.length; i++) {
    next.lines[i].start = null;
    next.lines[i].words.forEach((w) => {
      w.start = null;
      w.end = null;
    });
  }
  return { doc: next, cursor: { line, word: 0 } };
}

/** Where to play from to sync a line again: a little before it, or before the end of the line above. */
export function resumeAt(doc: SyncDoc, line: number, leadMs = 3000): number {
  for (let i = line - 1; i >= 0; i--) {
    const l = doc.lines[i];
    const last = [...l.words].reverse().find((w) => w.end !== null || w.start !== null);
    const end = last ? (last.end ?? last.start) : l.start;
    if (end !== null) return Math.max(0, end - leadMs);
  }
  return 0;
}

/** Move one line (and its words) or one word by `delta` ms. */
export function nudge(doc: SyncDoc, line: number, word: number | null, delta: number): SyncDoc {
  const next = structuredClone(doc);
  const l = next.lines[line];
  if (!l) return doc;
  const move = (v: number | null) => (v === null ? null : Math.max(0, v + delta));
  if (word === null) {
    l.start = move(l.start);
    l.words.forEach((w) => {
      w.start = move(w.start);
      w.end = move(w.end);
    });
  } else {
    const w = l.words[word];
    if (!w) return doc;
    w.start = move(w.start);
    if (w.end !== null && w.start !== null && w.end <= w.start) w.end = w.start + 1;
    if (word === 0) l.start = w.start;
  }
  return next;
}

// --- fixing marks: segments, edges, replaying a line -------------------------------------------------------------

/** A marked word or line, selected to fix it: `word` null for a whole line. */
export interface Selection {
  line: number;
  word: number | null;
}

export type Edge = "start" | "end";

/** A word's last moments when nothing marks its end: until the next line, at most this long. */
const OPEN_END_MS = 1500;
/** A line timed as a whole is drawn this long when no line follows it. */
const LAST_LINE_MS = 4000;

/** A marked word or line as the timeline draws it: when it starts and (effectively) ends, in ms of song time. */
export interface Segment extends Selection {
  text: string;
  start: number;
  end: number;
  /** The end was marked (the key was let go, or the next word was tapped); otherwise it's where the next one starts. */
  endMarked: boolean;
}

function nextLineStart(doc: SyncDoc, line: number): number | null {
  for (let i = line + 1; i < doc.lines.length; i++) {
    const start = doc.lines[i].start;
    if (start !== null) return start;
  }
  return null;
}

/** Where a marked word ends: its own end, the next word's start, or (the line's last word) a little later. */
export function wordEnd(doc: SyncDoc, line: number, word: number): number | null {
  const l = doc.lines[line];
  const w = l?.words[word];
  if (!w || w.start === null) return null;
  if (w.end !== null) return w.end;
  const following = l.words[word + 1];
  if (following && following.start !== null) return Math.max(w.start + 1, following.start);
  const nextLine = nextLineStart(doc, line);
  const room = nextLine !== null && nextLine > w.start ? nextLine - w.start : OPEN_END_MS;
  return w.start + Math.max(1, Math.min(OPEN_END_MS, room));
}

/**
 * The marked words (words mode) or lines (lines mode) of lines `from`..`to`, in order. `skip` leaves out a word
 * being held (the timeline draws it growing instead).
 */
export function segments(doc: SyncDoc, mode: SyncMode, from = 0, to = doc.lines.length - 1, skip: Cursor | null = null): Segment[] {
  const out: Segment[] = [];
  for (let i = Math.max(0, from); i <= Math.min(to, doc.lines.length - 1); i++) {
    const l = doc.lines[i];
    if (mode === "lines") {
      if (l.start === null) continue;
      const next = nextLineStart(doc, i);
      out.push({ line: i, word: null, text: l.text, start: l.start, end: next !== null && next > l.start ? next : l.start + LAST_LINE_MS, endMarked: false });
      continue;
    }
    l.words.forEach((w, j) => {
      if (w.start === null || (skip && skip.line === i && skip.word === j)) return;
      out.push({ line: i, word: j, text: w.text.trim(), start: w.start, end: wordEnd(doc, i, j) ?? w.start + 1, endMarked: w.end !== null });
    });
  }
  return out;
}

/** The time of a selection's start or end (a line's end is its last word's), or null when it isn't marked. */
export function edgeTime(doc: SyncDoc, sel: Selection, edge: Edge): number | null {
  const l = doc.lines[sel.line];
  if (!l) return null;
  if (sel.word === null) {
    if (edge === "start") return l.start;
    const last = l.words.length - 1;
    return last >= 0 && l.words[last].start !== null ? wordEnd(doc, sel.line, last) : null;
  }
  const w = l.words[sel.word];
  if (!w || w.start === null) return null;
  return edge === "start" ? w.start : wordEnd(doc, sel.line, sel.word);
}

/**
 * Put a word's start or end at `ms` (in place). Neighbours stay in order: a start stays after the previous word's
 * start and before its own end; an end stays after its start and before the next word's start. A boundary two words
 * share (tapping makes a word end where the next starts) moves for both.
 */
function setWordEdge(line: SyncLine, word: number, edge: Edge, ms: number): void {
  const w = line.words[word];
  if (!w || w.start === null) return;
  const before = word > 0 ? line.words[word - 1] : undefined;
  const after = line.words[word + 1];
  const afterStart = after && after.start !== null ? after.start : null;
  if (edge === "start") {
    const low = before && before.start !== null ? before.start + 1 : 0;
    const ownEnd = w.end ?? afterStart;
    const high = ownEnd !== null ? ownEnd - 1 : Number.POSITIVE_INFINITY;
    const at = Math.round(Math.min(high, Math.max(low, ms)));
    // A shared boundary moves for both; an earlier start never leaves the word before overlapping it.
    if (before && before.end !== null && (before.end === w.start || before.end > at)) before.end = at;
    w.start = at;
    return;
  }
  const joined = after !== undefined && afterStart !== null && w.end !== null && afterStart === w.end;
  const low = w.start + 1;
  const high = joined ? (after.end ?? afterStart + OPEN_END_MS) - 1 : afterStart ?? Number.POSITIVE_INFINITY;
  const at = Math.round(Math.min(high, Math.max(low, ms)));
  if (joined) after.start = at;
  w.end = at;
}

/** Put a selection's start or end at `ms` (dragging an edge on the timeline). */
export function setEdge(doc: SyncDoc, sel: Selection, edge: Edge, ms: number): SyncDoc {
  const next = structuredClone(doc);
  const l = next.lines[sel.line];
  if (!l) return doc;
  if (sel.word === null) {
    if (edge === "start") {
      if (l.start === null) return doc;
      const first = l.words[0];
      if (first && first.start !== null && first.start === l.start) {
        // The line starts with its first word: they move together.
        setWordEdge(l, 0, "start", ms);
        l.start = first.start;
      } else l.start = Math.max(0, Math.round(ms));
      return next;
    }
    const last = l.words.length - 1;
    if (last < 0 || l.words[last].start === null) return doc;
    if (l.words[last].end === null) l.words[last].end = wordEnd(doc, sel.line, last);
    setWordEdge(l, last, "end", ms);
    return next;
  }
  setWordEdge(l, sel.word, edge, ms);
  const first = l.words[0];
  if (sel.word === 0 && edge === "start" && first.start !== null) l.start = first.start;
  return next;
}

/** Move a selection's start or end by `delta` ms. */
export function nudgeEdge(doc: SyncDoc, sel: Selection, edge: Edge, delta: number): SyncDoc {
  const at = edgeTime(doc, sel, edge);
  return at === null ? doc : setEdge(doc, sel, edge, at + delta);
}

/**
 * Move a whole selection by `delta` ms: a word keeps its length (shared boundaries move with it), a line moves with
 * all of its words.
 */
export function moveSelection(doc: SyncDoc, sel: Selection, delta: number): SyncDoc {
  if (sel.word === null) return nudge(doc, sel.line, null, delta);
  const start = edgeTime(doc, sel, "start");
  const end = edgeTime(doc, sel, "end");
  if (start === null || end === null || delta === 0) return doc;
  const hadEnd = doc.lines[sel.line].words[sel.word].end !== null;
  // The leading edge first, so the other one has room.
  let next = delta > 0 ? setEdge(doc, sel, "end", end + delta) : setEdge(doc, sel, "start", start + delta);
  next = delta > 0 ? setEdge(next, sel, "start", start + delta) : setEdge(next, sel, "end", end + delta);
  // An end nothing marked (the next word's start, or open) stays unmarked.
  if (!hadEnd) next.lines[sel.line].words[sel.word].end = null;
  return next;
}

/** What to play to hear a line again: from a little before it to a little after its end. */
export function replayRange(doc: SyncDoc, line: number, leadMs = 1000, tailMs = 400): { from: number; to: number } | null {
  const l = doc.lines[line];
  if (!l || l.start === null) return null;
  const ends = l.words.map((_, j) => wordEnd(doc, line, j)).filter((v): v is number => v !== null);
  const next = nextLineStart(doc, line);
  const end = ends.length ? Math.max(...ends) : next !== null && next > l.start ? next : l.start + LAST_LINE_MS;
  return { from: Math.max(0, l.start - leadMs), to: end + tailMs };
}

/** How a selection reads: "“world” 1.60–2.20 s", "line 3 at 4.10 s". */
export function describeSelection(doc: SyncDoc, sel: Selection): string {
  const seconds = (ms: number | null) => (ms === null ? "?" : (ms / 1000).toFixed(2));
  const start = edgeTime(doc, sel, "start");
  const end = edgeTime(doc, sel, "end");
  if (sel.word === null) return `line ${sel.line + 1} ${end !== null ? `${seconds(start)}–${seconds(end)} s` : `at ${seconds(start)} s`}`;
  return `“${doc.lines[sel.line]?.words[sel.word]?.text.trim() ?? ""}” ${seconds(start)}–${seconds(end)} s`;
}

/** Move everything by `delta` ms (the whole sync was early or late). */
export function shiftAll(doc: SyncDoc, delta: number): SyncDoc {
  return doc.lines.reduce((d, _, i) => nudge(d, i, null, delta), doc);
}

export function counts(doc: SyncDoc): { lines: number; linesMarked: number; words: number; wordsMarked: number } {
  let linesMarked = 0;
  let words = 0;
  let wordsMarked = 0;
  for (const l of doc.lines) {
    if (l.start !== null) linesMarked++;
    words += l.words.length;
    wordsMarked += l.words.filter((w) => w.start !== null).length;
  }
  return { lines: doc.lines.length, linesMarked, words, wordsMarked };
}

/** `[mm:ss.xx]` (or `<mm:ss.xx>` for a word). */
export function stamp(ms: number, word = false): string {
  const cs = Math.round(Math.max(0, ms) / 10);
  const minutes = Math.floor(cs / 6000);
  const seconds = Math.floor((cs % 6000) / 100);
  const hundredths = cs % 100;
  const body = `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}.${String(hundredths).padStart(2, "0")}`;
  return word ? `<${body}>` : `[${body}]`;
}

function lineWords(line: SyncLine): string {
  const out: string[] = [];
  line.words.forEach((w, i) => {
    out.push(stamp(w.start ?? 0, true) + w.text);
    const following = line.words[i + 1];
    if (w.end !== null && (!following || following.start === null || following.start - w.end > JOIN_MS)) out.push(stamp(w.end, true));
  });
  return out.join("");
}

/**
 * Enhanced LRC for the document: every timed line, with word timings where all of a line's words were marked.
 * Lines without a time are left out (the editor asks for every line before saving).
 */
export function toLrc(doc: SyncDoc, mode: SyncMode): string {
  return doc.lines
    .filter((l) => l.start !== null)
    .sort((a, b) => (a.start ?? 0) - (b.start ?? 0))
    .map((l) => {
      const timedWords = mode === "words" && l.words.length > 0 && l.words.every((w) => w.start !== null);
      return stamp(l.start ?? 0) + (timedWords ? lineWords(l) : l.text);
    })
    .join("\n");
}

/** The document as lyrics lines, for previewing the highlight before saving. */
export function previewLines(doc: SyncDoc, mode: SyncMode): Lyrics["lines"] {
  return doc.lines
    .filter((l) => l.start !== null)
    .sort((a, b) => (a.start ?? 0) - (b.start ?? 0))
    .map((l) => ({
      time_ms: l.start ?? 0,
      text: l.text,
      words:
        mode === "words" && l.words.every((w) => w.start !== null)
          ? l.words.map((w) => ({ time_ms: w.start ?? 0, end_ms: w.end, text: w.text }))
          : [],
    }));
}

/** A mark made at media position `positionMs` with `latencyMs` of delay (reaction and audio output) taken off. */
export function compensate(positionMs: number, latencyMs: number, speed: number): number {
  return Math.max(0, positionMs - latencyMs * speed);
}

/** The delay from taps against clicks: the median of each tap minus its click (the first taps are warm-up). */
export function measuredLatency(clicks: number[], taps: number[], warmup = 2): number | null {
  const diffs: number[] = [];
  for (const tap of taps) {
    const nearest = clicks.reduce((best, c) => (Math.abs(tap - c) < Math.abs(tap - best) ? c : best), clicks[0] ?? tap);
    const d = tap - nearest;
    if (d > -150 && d < 700) diffs.push(d);
  }
  const used = diffs.slice(warmup);
  if (used.length < 3) return null;
  const sorted = [...used].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  const median = sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  return Math.max(0, Math.min(600, Math.round(median)));
}
