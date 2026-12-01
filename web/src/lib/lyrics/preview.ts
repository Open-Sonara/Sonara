// Changing a track's lyrics (Phase 32a): the candidates the server lists, previewed against the song with a timing
// offset before one becomes the song's lyrics. Pure helpers, shared by the chooser, the preview bar and its host.

import type { Lyrics, LyricsCandidate } from "@/lib/api/types";
import { MAX_OFFSET_MS, activeLineIndex } from "@/lib/player/lyrics";

/** The nudge steps people can use: 10 ms, 100 ms and 1 s. */
export const PREVIEW_STEPS = [10, 100, 1000] as const;

export function clampOffset(ms: number): number {
  return Math.max(-MAX_OFFSET_MS, Math.min(MAX_OFFSET_MS, Math.round(ms)));
}

/** "Tap to set the offset": the line should start at `positionMs`, so the offset becomes the difference. */
export function tapOffset(lineTimeMs: number, positionMs: number): number {
  return clampOffset(positionMs - lineTimeMs);
}

/** "0.35 s", "1.2 s", "10 ms": a step or an offset, readably. */
export function formatMs(ms: number): string {
  const abs = Math.round(Math.abs(ms));
  if (abs < 1000 && abs % 100 !== 0) return `${abs} ms`;
  return `${Number((abs / 1000).toFixed(3))} s`;
}

/** What the offset does, in words (positive shows each line later). */
export function previewOffsetLabel(ms: number): string {
  if (ms === 0) return "As timed";
  return ms > 0 ? `Lines ${formatMs(ms)} later` : `Lines ${formatMs(ms)} earlier`;
}

/** The candidate as lyrics, so the usual renderers can show it following the song. */
export function candidateLyrics(candidate: LyricsCandidate, trackId: string, offsetMs: number): Lyrics {
  return {
    track_id: trackId,
    status: candidate.instrumental ? "instrumental" : "found",
    source: candidate.source,
    synced: candidate.synced,
    word_synced: candidate.word_synced,
    lines: candidate.lines,
    plain: candidate.plain,
    lrc: candidate.lrc,
    language: null,
    offset_ms: candidate.synced ? offsetMs : 0,
    locked: false,
    fetched_at: null,
    next_retry_at: null,
    error: null,
    lookup: "not_needed",
    share: "disabled",
    share_reason: null,
    can_report: false,
  };
}

const SOURCE_NAMES: Record<string, string> = {
  lrclib: "LRCLIB",
  embedded: "The file’s tags",
  sidecar: "The .lrc file",
  user: "Edited by hand",
  lrclib_original: "The original’s lyrics from LRCLIB, retimed",
  retimed: "The original recording’s lyrics, retimed",
  lrcred: "lrc.red",
};

/** Where a candidate comes from, for its card. */
export function candidateSource(candidate: Pick<LyricsCandidate, "source" | "current">): string {
  const name = SOURCE_NAMES[candidate.source] ?? candidate.source;
  return candidate.current ? `In use now · ${name}` : name;
}

export const KIND_LABELS: Record<LyricsCandidate["kind"], string> = {
  word_synced: "Word by word",
  synced: "Synced",
  plain: "Plain text",
  instrumental: "Instrumental",
};

/** How the candidate's length compares with the song's (null when there's nothing to compare). */
export function lengthNote(candidate: Pick<LyricsCandidate, "duration_ms" | "duration_match">, trackMs: number | null): string | null {
  if (candidate.duration_match === true) return "Matches the song’s length";
  if (candidate.duration_match === null || !candidate.duration_ms || !trackMs) return null;
  const delta = Math.round((candidate.duration_ms - trackMs) / 1000);
  if (delta === 0) return "Matches the song’s length";
  return `${Math.abs(delta)} s ${delta > 0 ? "longer" : "shorter"} than the song`;
}

/** The first lines of a candidate, for its card. */
export function firstLines(candidate: Pick<LyricsCandidate, "lines" | "plain">, count = 2): string[] {
  const lines = candidate.lines.length ? candidate.lines.map((l) => l.text) : (candidate.plain ?? "").split("\n");
  return lines.map((l) => l.trim()).filter(Boolean).slice(0, count);
}

/** What confirming changes, from the lyrics stored now. */
export function replaceNote(current: Lyrics | undefined, candidate: Pick<LyricsCandidate, "current">): string {
  if (candidate.current) return "These are the song’s lyrics now; confirming keeps them with this timing.";
  if (!current || current.status === "unknown" || current.status === "none" || current.status === "error") return "The song has no lyrics yet.";
  if (current.status === "instrumental") return "Replaces “instrumental” (the song is marked as having no lyrics).";
  switch (current.source) {
    case "user":
      return "Replaces the lyrics edited by hand.";
    case "lrclib":
      return "Replaces the lyrics from LRCLIB.";
    case "lrclib_original":
      return "Replaces the original’s lyrics retimed from LRCLIB.";
    case "retimed":
      return "Replaces the original recording’s lyrics retimed to this version.";
    case "lrcred":
      return "Replaces the lyrics from lrc.red.";
    case "embedded":
      return "Replaces the lyrics from the file’s tags (the file isn’t changed).";
    case "sidecar":
      return "Replaces the lyrics from the .lrc file (the file isn’t changed).";
    default:
      return "Replaces the song’s lyrics.";
  }
}

/** How the chosen lyrics will be kept (so people know about sharing and lookups). */
export function keepNote(candidate: Pick<LyricsCandidate, "source">): string {
  const kept = "They’re kept over lookups and rescans until you reset the lyrics to the file.";
  if (candidate.source === "lrcred") return `They stay lyrics from lrc.red, credited to it, even if you change their timing; they can’t be shared to LRCLIB. ${kept}`;
  return candidate.source === "lrclib" || candidate.source === "lrclib_original"
    ? `They stay lyrics from LRCLIB, so they can’t be shared back to it. ${kept}`
    : kept;
}

/** How retimed lyrics were made: "This version plays 1.25 times as fast as the original (by their measured tempo)." */
export function retimedNote(candidate: Pick<LyricsCandidate, "ratio" | "ratio_basis">): string | null {
  const ratio = candidate.ratio;
  if (!ratio || ratio <= 0) return null;
  const basis = candidate.ratio_basis === "bpm" ? "by their measured tempo" : "by their lengths";
  if (Math.abs(ratio - 1) < 0.005) return `This version plays at the original’s speed (${basis}), so the timings are the original’s.`;
  const times = (ratio >= 1 ? ratio : 1 / ratio).toLocaleString("en-US", { maximumFractionDigits: 2 });
  return `This version plays ${times} times as ${ratio >= 1 ? "fast" : "slow"} as the original (${basis}), so every timing was ${ratio >= 1 ? "brought forward" : "pushed back"} to match.`;
}

/** A line stays the one to tap for this long after it shows, so a tap right as it starts still times it. */
export const TAP_GRACE_MS = 1500;

/**
 * The line "tap to set the offset" times: the one picked, else the next line to come at `positionMs` with the
 * current offset (a line that showed less than `TAP_GRACE_MS` ago still counts: with nearly right timing, the line
 * shows just as it's sung, which is when the tap comes). Null when there are no lines.
 */
export function tapTarget(lines: { time_ms: number }[], positionMs: number, offsetMs: number, picked: number | null): number | null {
  if (lines.length === 0) return null;
  if (picked !== null) return Math.max(0, Math.min(lines.length - 1, picked));
  const next = activeLineIndex(lines, positionMs - TAP_GRACE_MS + 1, offsetMs) + 1;
  return next < lines.length ? next : lines.length - 1;
}

export type PreviewShortcut = { type: "nudge"; delta: number } | { type: "tap" } | { type: "reset" };

type KeyInput = Pick<KeyboardEvent, "code" | "shiftKey" | "altKey" | "ctrlKey" | "metaKey" | "repeat">;

/**
 * Preview shortcuts: [ and ] move the lines 100 ms earlier or later (Shift: 1 s, Alt: 10 ms), T taps the offset,
 * 0 resets it. Keyed by position (`code`), so they're the same keys on every layout.
 */
export function previewShortcut(event: KeyInput): PreviewShortcut | null {
  if (event.ctrlKey || event.metaKey) return null;
  if (event.code === "BracketLeft" || event.code === "BracketRight") {
    const step = event.shiftKey ? 1000 : event.altKey ? 10 : 100;
    return { type: "nudge", delta: event.code === "BracketLeft" ? -step : step };
  }
  if (event.shiftKey || event.altKey || event.repeat) return null;
  if (event.code === "KeyT") return { type: "tap" };
  if (event.code === "Digit0") return { type: "reset" };
  return null;
}
