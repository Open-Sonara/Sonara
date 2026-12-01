import type { Lyrics, LyricsLine } from "@/lib/api/types";

/**
 * Index of the line being sung at `positionMs`, with the lyrics offset
 * applied (a positive offset shows every line later). -1 before the first line.
 */
export function activeLineIndex(lines: Pick<LyricsLine, "time_ms">[], positionMs: number, offsetMs = 0): number {
  const t = positionMs - offsetMs;
  let lo = 0;
  let hi = lines.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].time_ms <= t) {
      found = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return found;
}

/** Seeking lands this far into a line, so rounding in the media element can’t leave the previous line lit. */
const LINE_SEEK_LEAD_MS = 50;

/** Where to seek (seconds) so that a line is the current one. */
export function seekTimeForLine(line: Pick<LyricsLine, "time_ms">, offsetMs = 0): number {
  return Math.max(0, (line.time_ms + offsetMs + LINE_SEEK_LEAD_MS) / 1000);
}

export const OFFSET_STEP_MS = 100;
export const MAX_OFFSET_MS = 60_000;

export function nudgeOffset(current: number, delta: number): number {
  return Math.max(-MAX_OFFSET_MS, Math.min(MAX_OFFSET_MS, current + delta));
}

export function offsetLabel(offsetMs: number): string {
  if (offsetMs === 0) return "In sync";
  const s = (Math.abs(offsetMs) / 1000).toFixed(1);
  return offsetMs > 0 ? `Lines ${s} s later` : `Lines ${s} s earlier`;
}

export type LyricsView = "loading" | "looking" | "synced" | "plain" | "none" | "instrumental" | "error" | "disabled";

/** What the panel shows for a lyrics payload (`looking` while a lookup runs). */
export function lyricsView(lyrics: Lyrics | undefined, looking: boolean): LyricsView {
  if (!lyrics) return "loading";
  if (lyrics.status === "found") return lyrics.synced && lyrics.lines.length > 0 ? "synced" : lyrics.plain ? "plain" : "none";
  if (looking) return "looking";
  if (lyrics.status === "instrumental") return "instrumental";
  if (lyrics.status === "error") return "error";
  if (lyrics.lookup === "disabled") return "disabled";
  return "none";
}

export const LYRICS_SOURCE_LABELS: Record<string, string> = {
  user: "Edited",
  embedded: "From the file’s tags",
  sidecar: "From an .lrc file",
  lrclib: "From LRCLIB",
  lrclib_original: "The original’s lyrics from LRCLIB, retimed to this version (adjust the timing or sync it yourself if it drifts)",
  retimed: "The original recording’s lyrics, retimed to this version (adjust the timing or sync it yourself if it drifts)",
  lrcred: "From lrc.red",
};

/** Rough check that text is LRC: most non-empty lines carry a [mm:ss] timestamp. */
export function looksLikeLrc(text: string): boolean {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) return false;
  const timed = lines.filter((l) => /^\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]/.test(l)).length;
  return timed / lines.length >= 0.5;
}

// --- word by word -----------------------------------------------------------------------------------------------

/** A word to light up: its text (with the space after it) and when it's sung, in ms before the lyrics offset. */
export interface TimedWord {
  text: string;
  start: number;
  end: number;
}

/** A line's last word without an end time lasts at most this long. */
const LAST_WORD_MAX_MS = 1500;
/** The last line of a song is given this long when there's no next line to hand over to. */
const LAST_LINE_MS = 4000;
/** Estimates: roughly how long a letter takes to sing, the shortest sung line, and the share of the gap sung. */
const MS_PER_LETTER = 70;
const MIN_SUNG_MS = 500;
const SUNG_SHARE = 0.92;

/** A line's word timings (lyrics cached by an older version have none). */
export function wordsOf(line: LyricsLine): LyricsLine["words"] {
  return Array.isArray(line.words) ? line.words : [];
}

/** The line's own word timings, each with an end: its own, else the next word's start, else when the line hands over. */
export function exactWords(line: LyricsLine, nextLineMs: number | null): TimedWord[] {
  const words = wordsOf(line);
  return words.map((word, i) => {
    const next = words[i + 1];
    const handover = next ? next.time_ms : Math.min(nextLineMs ?? Infinity, word.time_ms + LAST_WORD_MAX_MS);
    const end = word.end_ms ?? handover;
    return { text: word.text, start: word.time_ms, end: Math.max(word.time_ms + 1, end) };
  });
}

/** Words of a line with the spaces and punctuation after each kept, so they join into the line again. */
export function splitWords(text: string): string[] {
  const parts: string[] = [];
  let lead = "";
  const push = (segment: string, wordLike: boolean) => {
    if (wordLike) {
      parts.push(lead + segment);
      lead = "";
    } else if (parts.length) parts[parts.length - 1] += segment;
    else lead += segment;
  };
  if (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function") {
    for (const s of new Intl.Segmenter(undefined, { granularity: "word" }).segment(text)) push(s.segment, Boolean(s.isWordLike));
  } else {
    for (const m of text.matchAll(/(\S+)(\s*)/g)) {
      push(m[1], true);
      push(m[2], false);
    }
  }
  if (lead && parts.length) parts[parts.length - 1] += lead;
  else if (lead) parts.push(lead);
  return parts;
}

const letters = (text: string) => (text.match(/[\p{L}\p{N}]/gu) ?? []).length;

/**
 * Estimated word timings for a line timed as a whole: the line is sung at a steady pace (longer words take longer)
 * within the time before the next line. A guess, shown only when the listener asks for it.
 */
export function estimateWords(line: LyricsLine, nextLineMs: number | null): TimedWord[] {
  const parts = splitWords(line.text);
  if (parts.length === 0) return [];
  const available = Math.max(1, (nextLineMs ?? line.time_ms + LAST_LINE_MS) - line.time_ms);
  const weights = parts.map((p) => letters(p) + 1);
  const total = weights.reduce((a, b) => a + b, 0);
  const sung = Math.max(1, Math.min(available * SUNG_SHARE, Math.max(MIN_SUNG_MS, letters(line.text) * MS_PER_LETTER)));
  let at = line.time_ms;
  return parts.map((text, i) => {
    const length = (sung * weights[i]) / total;
    const word = { text, start: Math.round(at), end: Math.round(at + length) };
    at += length;
    return word;
  });
}

/** What to light up in a line: its own word timings, an estimate when the listener wants one, or nothing. */
export function lineWordTimings(
  line: LyricsLine,
  nextLineMs: number | null,
  prefs: { word_highlight: boolean; estimate_words: boolean },
): { words: TimedWord[]; estimated: boolean } | null {
  if (!prefs.word_highlight) return null;
  if (wordsOf(line).length) return { words: exactWords(line, nextLineMs), estimated: false };
  if (prefs.estimate_words && line.text.trim()) return { words: estimateWords(line, nextLineMs), estimated: true };
  return null;
}

/** How much of a word has been sung at `t` (ms, offset already taken off): 0 to 1. */
export function wordFill(word: Pick<TimedWord, "start" | "end">, t: number): number {
  return Math.min(1, Math.max(0, (t - word.start) / Math.max(1, word.end - word.start)));
}
