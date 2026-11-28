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
};

/** Rough check that text is LRC: most non-empty lines carry a [mm:ss] timestamp. */
export function looksLikeLrc(text: string): boolean {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) return false;
  const timed = lines.filter((l) => /^\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]/.test(l)).length;
  return timed / lines.length >= 0.5;
}
