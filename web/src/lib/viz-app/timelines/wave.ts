/**
 * Sonara Visualizer (Phase 44): the loudness the timeline editor draws under its marks. From the stored analysis (20 values
 * a second, `contracts-envelope.md`), else from the song's 160 waveform bars. Pure, without the engine.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Waveform } from "@/lib/api/types";
import type { StoredAnalysisAnswer } from "./api";

export interface Loudness {
  /** Values a second. */
  rate: number;
  /** 0–1, one per step. */
  values: Float32Array;
  /** Seconds the values cover (the rest of a long song wasn't analysed). */
  covers: number;
  /** "stored": the stored analysis; "bars": the coarse waveform of the seek bar. */
  basis: "stored" | "bars";
}

function bytes(base64: string): Uint8Array {
  const text = atob(base64);
  const out = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i += 1) out[i] = text.charCodeAt(i);
  return out;
}

/** The peaks (or levels) of the stored analysis as 0–1 amplitudes; null when it can't be read. */
export function loudnessOfAnalysis(answer: Pick<StoredAnalysisAnswer, "fps" | "covers_ms" | "levels" | "peaks">): Loudness | null {
  try {
    const raw = bytes(answer.peaks ?? answer.levels);
    if (!raw.length || !(answer.fps > 0)) return null;
    const values = new Float32Array(raw.length);
    // The bytes are square roots of the amplitude: drawn that way, quiet parts stay visible.
    for (let i = 0; i < raw.length; i += 1) values[i] = raw[i] / 255;
    return { rate: answer.fps, values, covers: answer.covers_ms / 1000, basis: "stored" };
  } catch {
    return null;
  }
}

export function loudnessOfBars(waveform: Pick<Waveform, "bars" | "covers_ms" | "duration_ms">): Loudness | null {
  const covers = (waveform.covers_ms || waveform.duration_ms || 0) / 1000;
  if (!waveform.bars.length || !(covers > 0)) return null;
  const values = Float32Array.from(waveform.bars, (b) => Math.max(0, Math.min(255, b)) / 255);
  return { rate: values.length / covers, values, covers, basis: "bars" };
}

/** The loudest value in each of `count` columns from `from` to `to` seconds (0 outside what was analysed). */
export function columns(loudness: Loudness, from: number, to: number, count: number): Float32Array {
  const out = new Float32Array(Math.max(0, count));
  if (!(to > from) || count <= 0) return out;
  const { rate, values } = loudness;
  const step = (to - from) / count;
  for (let c = 0; c < count; c += 1) {
    const t0 = from + c * step;
    if (t0 > loudness.covers) break;
    const a = Math.max(0, Math.floor(t0 * rate));
    const b = Math.min(values.length - 1, Math.max(a, Math.ceil((t0 + step) * rate)));
    let most = 0;
    for (let i = a; i <= b; i += 1) if (values[i] > most) most = values[i];
    // Between two values (zoomed in far), interpolate instead of drawing steps.
    if (b === a && a + 1 < values.length) {
      const x = t0 * rate - a;
      most = values[a] * (1 - x) + values[a + 1] * x;
    }
    out[c] = most;
  }
  return out;
}
