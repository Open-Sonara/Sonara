// The sync editor's timeline strip (Phase 32b): a window of song time around the playhead, drawn at a fixed scale.
// Pure view math: where a time is on the strip and back, the ruler's ticks, the waveform under the window, and how
// far a held word's fill has grown.

import { splitWords } from "@/lib/player/lyrics";

/** Pixels per millisecond the strip can be zoomed to (60, 120 and 240 px a second). */
export const ZOOMS = [0.06, 0.12, 0.24] as const;
/** Where the playhead sits across the strip while it follows the song (more room for what's coming). */
export const PLAYHEAD_AT = 0.3;

export interface TimelineView {
  /** The time at the anchor, in ms of song time. */
  center: number;
  /** 0–1 across the strip. */
  anchor: number;
  width: number;
  pxPerMs: number;
}

/** The time at the strip's left edge. */
export function viewStart(view: TimelineView): number {
  return view.center - (view.anchor * view.width) / view.pxPerMs;
}

export function viewEnd(view: TimelineView): number {
  return viewStart(view) + view.width / view.pxPerMs;
}

export function timeToX(ms: number, view: TimelineView): number {
  return (ms - viewStart(view)) * view.pxPerMs;
}

export function xToTime(x: number, view: TimelineView): number {
  return viewStart(view) + x / view.pxPerMs;
}

/** A tick every 100 ms, 250 ms, 500 ms, 1 s, 2 s, 5 s or 10 s, whichever keeps them at least `minGap` px apart. */
export function tickStep(pxPerMs: number, minGap = 48): number {
  for (const step of [100, 250, 500, 1000, 2000, 5000, 10_000]) if (step * pxPerMs >= minGap) return step;
  return 30_000;
}

/** The ruler's ticks between two times (labelled ones on whole seconds, or every tick when they're further apart). */
export function rulerTicks(fromMs: number, toMs: number, pxPerMs: number): { ms: number; label: string | null }[] {
  const step = tickStep(pxPerMs);
  const ticks: { ms: number; label: string | null }[] = [];
  for (let ms = Math.max(0, Math.ceil(fromMs / step) * step); ms <= toMs; ms += step) {
    ticks.push({ ms, label: ms % 1000 === 0 ? clock(ms) : null });
  }
  return ticks;
}

/** "1:05", "0:07". */
export function clock(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

/**
 * The loudness (0–255) at `count` evenly spaced times across `fromMs`–`toMs`, read off the track's bars (spread over
 * `durationMs`: the song, or as much of a long one as was analyzed) with linear interpolation. Outside of it: 0.
 */
export function waveformSlice(bars: number[], durationMs: number, fromMs: number, toMs: number, count: number): number[] {
  if (bars.length === 0 || !(durationMs > 0) || count <= 0) return [];
  const out: number[] = [];
  const span = toMs - fromMs;
  for (let i = 0; i < count; i++) {
    const t = fromMs + (count === 1 ? 0 : (span * i) / (count - 1));
    if (t < 0 || t > durationMs) {
      out.push(0);
      continue;
    }
    const pos = (t / durationMs) * bars.length - 0.5;
    const lo = Math.max(0, Math.min(bars.length - 1, Math.floor(pos)));
    const hi = Math.min(bars.length - 1, lo + 1);
    const frac = Math.max(0, Math.min(1, pos - lo));
    const value = (bars[lo] ?? 0) * (1 - frac) + (bars[hi] ?? 0) * frac;
    out.push(Math.max(0, Math.min(255, value)));
  }
  return out;
}

/** An SVG path of a waveform drawn around a center line in a box `width`×`height`. */
export function waveformPath(values: number[], width: number, height: number): string {
  if (values.length < 2) return "";
  const mid = height / 2;
  const x = (i: number) => ((i / (values.length - 1)) * width).toFixed(1);
  const amp = (v: number) => Math.max(0.5, (v / 255) * (mid - 1));
  const top = values.map((v, i) => `${i === 0 ? "M" : "L"}${x(i)},${(mid - amp(v)).toFixed(1)}`).join("");
  const bottom = values.map((_, i) => values.length - 1 - i).map((i) => `L${x(i)},${(mid + amp(values[i])).toFixed(1)}`).join("");
  return `${top}${bottom}Z`;
}

const letters = (text: string) => (text.match(/[\p{L}\p{N}]/gu) ?? []).length;

/** Roughly how long a word takes to sing (for the held word's fill): 90 ms a letter, between 250 ms and 1.5 s. */
export function expectedWordMs(text: string): number {
  const count = splitWords(text).reduce((n, w) => n + letters(w), 0);
  return Math.max(250, Math.min(1500, count * 90));
}

/** How far a held word's fill has grown: 0–1 of its expected length, sped up or slowed with the song. */
export function holdProgress(elapsedMs: number, text: string, speed = 1): number {
  return Math.max(0, Math.min(1, (elapsedMs * speed) / expectedWordMs(text)));
}
