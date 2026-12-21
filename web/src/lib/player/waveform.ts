import type { Waveform } from "@/lib/api/types";

/** The preference (in the preferences JSON) that turns the waveform seek bar off; on when unset. */
export const WAVEFORM_PREFERENCE = "waveform_seek";

export function waveformEnabled(preferences: Record<string, unknown> | null | undefined): boolean {
  return preferences?.[WAVEFORM_PREFERENCE] !== false;
}

export const waveformKey = (trackId: string) => ["tracks", trackId, "waveform"] as const;

/** Waveforms are cached by the server for a day; fetch each track's once. */
export const WAVEFORM_STALE_MS = 24 * 60 * 60 * 1000;

/** How many bars fit a width (a 3 px bar and a 1 px gap each), between 24 and the 160 the server sends. */
export function barsForWidth(width: number, available = 160): number {
  if (!Number.isFinite(width) || width <= 0) return Math.min(available, 80);
  return Math.max(Math.min(24, available), Math.min(available, Math.floor(width / 4)));
}

/** Fewer bars for a narrow bar: each keeps the loudest of the values it covers (0–255). */
export function downsample(bars: number[], count: number): number[] {
  const n = Math.max(0, Math.floor(count));
  if (n === 0 || bars.length === 0) return [];
  if (n >= bars.length) return bars.map(clampBar);
  const out: number[] = [];
  for (let i = 0; i < n; i++) {
    const start = Math.floor((i * bars.length) / n);
    const end = Math.max(start + 1, Math.floor(((i + 1) * bars.length) / n));
    let max = 0;
    for (let j = start; j < end; j++) max = Math.max(max, clampBar(bars[j]));
    out.push(max);
  }
  return out;
}

function clampBar(value: number): number {
  return Number.isFinite(value) ? Math.min(255, Math.max(0, value)) : 0;
}

/** A bar's height in a box of `height` px: at least 2 px so silence still shows the shape of the track. */
export function barHeight(value: number, height: number): number {
  return Math.max(2, (clampBar(value) / 255) * height);
}

/** The part of the song (0–1) its waveform shows: 1, unless it's longer than the server analyzes. */
export function coveredPart(waveform: Pick<Waveform, "duration_ms" | "covers_ms"> | null | undefined): number {
  const whole = waveform?.duration_ms ?? 0;
  const covers = waveform?.covers_ms ?? whole;
  return whole > 0 && covers > 0 && covers < whole ? covers / whole : 1;
}

/** As many bars for the whole song, for a drawing that knows nothing of covered parts: the rest of the song has bars of 0. */
export function overWholeSong(bars: number[], covered: number): number[] {
  if (covered >= 1 || bars.length === 0) return bars;
  const shown = Math.max(1, Math.round(bars.length * covered));
  return [...downsample(bars, shown), ...new Array<number>(bars.length - shown).fill(0)];
}

/** Whether bar `index` of `count` is in the played part (its middle is before the position). */
export function isPlayed(index: number, count: number, position: number, duration: number): boolean {
  if (!(duration > 0) || count <= 0) return false;
  return (index + 0.5) / count <= Math.min(1, Math.max(0, position / duration));
}
