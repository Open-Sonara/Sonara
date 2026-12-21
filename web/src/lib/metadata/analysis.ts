import type { AnalysisFeatures } from "@/lib/api/types";
import { coveredPart } from "@/lib/player/waveform";

const DASH = "—";
const num = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);

export function formatLufs(v: number | null | undefined): string {
  return num(v) ? `${v.toFixed(1)} LUFS` : DASH;
}

export function formatLu(v: number | null | undefined): string {
  return num(v) ? `${v.toFixed(1)} LU` : DASH;
}

export function formatDbfs(v: number | null | undefined): string {
  return num(v) ? `${v.toFixed(1)} dBFS` : DASH;
}

/** "128 BPM" plus how regular the beat is, when known. */
export function formatBpm(bpm: number | null | undefined, confidence?: number | null): string {
  if (!num(bpm)) return DASH;
  const base = `${Math.round(bpm)} BPM`;
  return num(confidence) ? `${base} (${confidenceWord(confidence)} beat)` : base;
}

export function confidenceWord(v: number): string {
  if (v >= 0.75) return "steady";
  if (v >= 0.45) return "fairly steady";
  return "irregular";
}

/** "A minor · 8A" */
export function formatKey(key: string | null | undefined, mode: string | null | undefined, camelot?: string | null): string {
  if (!key) return DASH;
  const name = mode ? `${key} ${mode}` : key;
  return camelot ? `${name} · ${camelot}` : name;
}

export function formatSilence(ms: number | null | undefined): string {
  if (!num(ms)) return DASH;
  if (ms < 50) return "None";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** Estimates are 0–1; shown as a rounded percentage. */
export function formatEstimate(v: number | null | undefined): string {
  return num(v) ? `${Math.round(Math.min(1, Math.max(0, v)) * 100)}%` : DASH;
}

export const NOT_INCLUDED_LABELS: Record<string, string> = {
  instrumentalness: "Instrumentalness",
  vocal_presence: "Vocal presence",
  acousticness: "Acousticness",
  embeddings: "Similarity embeddings",
  gpu_acceleration: "GPU acceleration",
};

export function notIncludedLabel(name: string): string {
  if (NOT_INCLUDED_LABELS[name]) return NOT_INCLUDED_LABELS[name];
  const words = name.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export interface AnalysisRow {
  label: string;
  value: string;
  estimate?: boolean;
  hint?: string;
}

/** The measured values as label/value rows, in display order. */
export function analysisRows(f: AnalysisFeatures): AnalysisRow[] {
  return [
    { label: "Tempo", value: formatBpm(f.bpm, f.bpm_confidence) },
    { label: "Key", value: formatKey(f.key, f.mode, f.camelot), hint: f.camelot ? "Camelot code for harmonic mixing" : undefined },
    { label: "Loudness", value: formatLufs(f.loudness_lufs), hint: "Integrated, EBU R128" },
    { label: "Loudness range", value: formatLu(f.loudness_range_lu) },
    { label: "Peak", value: formatDbfs(f.peak_dbfs) },
    { label: "Silence at start", value: formatSilence(f.leading_silence_ms) },
    // of a long song only the beginning was heard: what comes before the cut isn't its end
    { label: "Silence at end", value: coveredPart(f) < 1 ? DASH : formatSilence(f.trailing_silence_ms) },
    { label: "Energy", value: formatEstimate(f.energy_estimate), estimate: true },
    { label: "Danceability", value: formatEstimate(f.danceability_estimate), estimate: true },
  ];
}

/** Why "Analyze now" failed: 503 means FFmpeg isn't installed where the server runs. */
export function analyzeErrorMessage(status: number | undefined, message: string | undefined): string {
  if (status === 503) return "FFmpeg isn’t installed on the server, so audio can’t be analyzed. The Docker image includes it; a manual install needs ffmpeg on the worker’s PATH.";
  return message || "The analysis didn’t complete.";
}
