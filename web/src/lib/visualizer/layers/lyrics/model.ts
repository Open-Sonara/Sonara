/** Lyrics as something to draw: lines with words that light up, and the quiet stretches between them. Pure. */
import type { MediaLyricsLine } from "../../render/types";

export interface SungWord {
  /** Characters of the line, with the space after it. */
  from: number;
  to: number;
  /** Seconds. */
  start: number;
  end: number;
}

export interface Item {
  kind: "line" | "gap";
  text: string;
  start: number;
  end: number;
  /** Empty when only the line's own time is known. */
  words: SungWord[];
  /** Counts lines, not gaps. */
  line: number;
}

export interface Model {
  items: Item[];
  /** Some word times are a guess the person asked for. */
  estimated: boolean;
}

/** Quiet stretches longer than this are shown as such. */
const GAP_S = 4.5;
/** A line without an end is sung for this long at most. */
const LINE_S = 6;

function wordsOf(line: MediaLyricsLine, end: number): SungWord[] {
  const words = line.words ?? [];
  const out: SungWord[] = [];
  let at = 0;
  for (let i = 0; i < words.length; i += 1) {
    const { text, start_ms, end_ms } = words[i];
    const bare = text.trim();
    if (!bare) continue;
    // They normally join into the line; when somebody's file differs a little, look for them.
    const found = line.text.indexOf(bare, at);
    if (found < 0) return [];
    const last = out[out.length - 1];
    if (last) last.to = found;
    const start = start_ms / 1000;
    const until = (end_ms ?? words[i + 1]?.start_ms ?? Math.min(end * 1000, start_ms + 1500)) / 1000;
    out.push({ from: last ? found : 0, to: found + bare.length, start, end: Math.max(start + 0.05, until) });
    at = found + bare.length;
  }
  if (out.length) out[out.length - 1].to = line.text.length;
  return out;
}

export function modelOf(lines: readonly MediaLyricsLine[]): Model {
  const items: Item[] = [];
  let estimated = false;
  // Two lines at the same moment (two voices, a translation in the file) stand together.
  const rows: MediaLyricsLine[] = [];
  for (const line of [...lines].sort((a, b) => a.start_ms - b.start_ms)) {
    const before = rows[rows.length - 1];
    if (before && before.start_ms === line.start_ms && before.text.trim() && line.text.trim()) rows[rows.length - 1] = { ...before, text: `${before.text.trimEnd()}\n${line.text}` };
    else rows.push(line);
  }
  let line = 0;
  let quiet = 0;
  const gap = (from: number, to: number) => {
    if (to - from >= GAP_S) items.push({ kind: "gap", text: "", start: from, end: to, words: [], line });
  };
  rows.forEach((row, i) => {
    const start = row.start_ms / 1000;
    // An empty line, or only a note: the music goes on without words.
    if (!/[\p{L}\p{N}]/u.test(row.text)) return;
    const next = rows[i + 1] ? rows[i + 1].start_ms / 1000 : Infinity;
    const said = row.end_ms ? row.end_ms / 1000 : 0;
    const text = row.text.trim();
    const words = wordsOf({ ...row, text }, Math.min(next, start + LINE_S));
    const sung = words.length ? words[words.length - 1].end : 0;
    const end = Math.max(start + 0.3, Math.min(next, said || sung || Math.min(next, start + LINE_S)));
    gap(quiet, start);
    items.push({ kind: "line", text, start, end, words, line });
    estimated ||= Boolean(row.estimated) && words.length > 0;
    line += 1;
    quiet = end;
  });
  return { items, estimated };
}

/** The last item that has begun, −1 before the first. */
export function itemAt(items: readonly Item[], t: number): number {
  let low = 0;
  let high = items.length - 1;
  let found = -1;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (items[middle].start <= t) {
      found = middle;
      low = middle + 1;
    } else high = middle - 1;
  }
  return found;
}

/** 0–1: how much of a word is sung. */
export function sungOf(word: SungWord, t: number): number {
  if (t <= word.start) return 0;
  return t >= word.end ? 1 : (t - word.start) / (word.end - word.start);
}

/** Index of the next line at or after an item, or −1. */
export function lineFrom(items: readonly Item[], from: number): number {
  for (let i = Math.max(0, from); i < items.length; i += 1) if (items[i].kind === "line") return i;
  return -1;
}

/**
 * Breaks a line into rows for the large style: `count` rows of about the same length, never inside a word, given where
 * it may break. Returns character ranges.
 */
export function posterRows(pieces: readonly string[]): { from: number; to: number }[] {
  const total = pieces.reduce((sum, p) => sum + p.trimEnd().length, 0);
  const count = Math.max(1, Math.min(4, pieces.length, Math.round(Math.sqrt(total / 3.8))));
  const rows: { from: number; to: number }[] = [];
  const goal = total / count;
  let from = 0;
  let at = 0;
  let used = 0;
  pieces.forEach((piece, i) => {
    const length = piece.trimEnd().length;
    const left = count - rows.length;
    // Break before this piece when the row is nearer to its goal without it.
    if (used > 0 && left > 1 && (used + length / 2 > goal || pieces.length - i < left)) {
      rows.push({ from, to: at });
      from = at;
      used = 0;
    }
    at += piece.length;
    used += length;
  });
  rows.push({ from, to: at });
  return rows;
}

/** Unsynced lyrics in pages of at most `most` rows (`rowsOf` breaks a line); pages end between verses where they can. */
export function pagesOf(plain: string, most: number, rowsOf: (line: string) => string[]): string[] {
  const pages: string[] = [];
  let page: string[] = [];
  let rows = 0;
  const verses = plain
    .replace(/\r\n?/g, "\n")
    .split(/\n\s*\n/)
    .map((v) => v.split("\n").map((l) => l.trim()).filter(Boolean).map(rowsOf))
    .filter((v) => v.length);
  const close = () => {
    if (page.length) pages.push(page.join("\n"));
    page = [];
    rows = 0;
  };
  for (const verse of verses) {
    const needs = verse.reduce((sum, l) => sum + l.length, 0);
    if (rows > 0 && rows + 1 + needs > most) close();
    if (rows > 0) {
      // An empty row: a character without width, or it would vanish when the text is set.
      page.push("\u200b");
      rows += 1;
    }
    for (const line of verse) {
      if (rows > 0 && rows + line.length > most) close();
      page.push(...line);
      rows += line.length;
    }
  }
  close();
  return pages;
}
