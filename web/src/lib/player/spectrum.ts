/**
 * Frequency bands for custom components with `audio.spectrum` (MODULES.md "The bridge"): 64 values 0–255,
 * log-spaced, read from an AnalyserNode the audio engine taps from its Web Audio graph. Nothing here invents data:
 * without the graph (no Web Audio, or not started yet) `readSpectrum()` returns null and components get nothing.
 */
import { usesSoundProcessing } from "@/lib/player/sound";

export const SPECTRUM_BANDS = 64;
const MIN_HZ = 30;
const MAX_HZ = 16_000;

/**
 * Bin indices bounding each band (`bands + 1` strictly increasing edges within `binCount`), log-spaced from 30 Hz
 * to 16 kHz (or the Nyquist frequency). Low bands narrower than one bin get one bin each.
 */
export function bandEdges(binCount: number, sampleRate: number, bands = SPECTRUM_BANDS): number[] {
  const nyquist = sampleRate / 2;
  const top = Math.min(MAX_HZ, nyquist);
  const binOf = (hz: number) => Math.round((hz / nyquist) * binCount);
  const edges: number[] = [];
  for (let i = 0; i <= bands; i += 1) {
    const hz = MIN_HZ * Math.pow(top / MIN_HZ, i / bands);
    let edge = Math.max(binOf(hz), 1);
    if (i > 0) edge = Math.max(edge, edges[i - 1] + 1);
    edges.push(edge);
  }
  // Too few bins for the bands: squeeze the top so the last edge stays inside the data.
  const overflow = edges[bands] - binCount;
  if (overflow > 0) for (let i = 0; i <= bands; i += 1) edges[i] = Math.max(0, Math.min(edges[i], binCount - (bands - i)));
  return edges;
}

/** The loudest bin of each band (0–255). */
export function groupBands(data: ArrayLike<number>, edges: number[]): number[] {
  const out: number[] = [];
  for (let i = 0; i < edges.length - 1; i += 1) {
    let peak = 0;
    for (let j = edges[i]; j < edges[i + 1] && j < data.length; j += 1) if (data[j] > peak) peak = data[j];
    out.push(Math.max(0, Math.min(255, Math.round(peak))));
  }
  return out;
}

let analyser: AnalyserNode | null = null;
let problem: string | null = null;
let edgesFor: { bins: number; rate: number; edges: number[] } | null = null;
let buffer: Uint8Array<ArrayBuffer> | null = null;

/** Called by the audio engine when its graph is built (or can't be). */
export function setSpectrumSource(node: AnalyserNode | null, reason: string | null = null): void {
  analyser = node;
  problem = node ? null : reason;
  edgesFor = null;
  buffer = null;
}

/**
 * Whether this browser can give components a spectrum. `pending`: the audio graph starts with the first play.
 */
export function spectrumSupport(): { state: "ready" | "pending" | "unavailable"; reason: string | null } {
  if (analyser) return { state: "ready", reason: null };
  if (problem) return { state: "unavailable", reason: problem };
  if (typeof window !== "undefined" && !("AudioContext" in window))
    return { state: "unavailable", reason: "This browser doesn’t offer the Web Audio API, so components get no spectrum." };
  // The engine never builds the graph there (see `usesSoundProcessing`), so waiting for the first play would never end.
  if (typeof window !== "undefined" && !usesSoundProcessing())
    return {
      state: "unavailable",
      reason: "On iPhone and iPad the music plays without Web Audio unless “Equalizer, crossfades and volume normalization” is on (Settings → Playback, “On this iPhone or iPad”), so components get no spectrum.",
    };
  return { state: "pending", reason: null };
}

/** The current 64 bands, or null without an analyser. */
export function readSpectrum(): number[] | null {
  if (!analyser) return null;
  const bins = analyser.frequencyBinCount;
  const rate = analyser.context.sampleRate;
  if (!buffer || buffer.length !== bins) buffer = new Uint8Array(new ArrayBuffer(bins));
  if (!edgesFor || edgesFor.bins !== bins || edgesFor.rate !== rate) edgesFor = { bins, rate, edges: bandEdges(bins, rate) };
  analyser.getByteFrequencyData(buffer);
  return groupBands(buffer, edgesFor.edges);
}
