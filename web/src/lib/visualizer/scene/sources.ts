/** What mappings and the graph can listen to. */
import { bandLevel } from "../analysis/features";
import type { AnalysisFrame } from "../analysis/frame";
import type { AnalysisNeeds } from "../analysis/sources/types";
import type { BandRange } from "./schema";

export type SourceKind = "level" | "event" | "signed";
export type Need = "levels" | "tempo" | "stereo" | "spectrum" | "waveform";

export interface AudioSource {
  id: string;
  label: string;
  /** level: 0–1. event: 1 at the moment, falling to 0. signed: −1…1 (a mapping sees 0–1 around 0.5). */
  kind: SourceKind;
  needs: readonly Need[];
  /** Worked out, may be wrong: editors say so. */
  estimated: boolean;
  help?: string;
  read(frame: AnalysisFrame, moment: SourceMoment): number;
}

/** What isn't in the frame. */
export interface SourceMoment {
  /** Visual seconds (they stand still with the picture). */
  time: number;
  band: BandRange | undefined;
}

const DEFAULT_BAND: BandRange = { from: 60, to: 120 };
const unit = (x: number) => (x > 0 ? (x < 1 ? x : 1) : 0);

export const SOURCES: readonly AudioSource[] = [
  { id: "bass", label: "Bass", kind: "level", needs: ["levels"], estimated: false, read: (f) => f.bass },
  { id: "mid", label: "Middle", kind: "level", needs: ["levels"], estimated: false, read: (f) => f.mid },
  { id: "treble", label: "Treble", kind: "level", needs: ["levels"], estimated: false, read: (f) => f.treble },
  { id: "energy", label: "Overall level", kind: "level", needs: ["levels"], estimated: false, help: "How loud it is, compared with the rest of this song", read: (f) => f.energy },
  { id: "band", label: "Frequency range", kind: "level", needs: ["spectrum"], estimated: false, read: (f, m) => bandLevel(f, (m.band ?? DEFAULT_BAND).from, (m.band ?? DEFAULT_BAND).to) },
  { id: "peak", label: "Peak", kind: "level", needs: ["levels"], estimated: false, read: (f) => f.peak },
  { id: "loudness", label: "Loudness", kind: "level", needs: ["levels"], estimated: true, help: "Over 3 seconds: follows quiet and loud parts, not single notes", read: (f) => (f.loudness === null ? 0 : unit((f.loudness + 40) / 34)) },
  { id: "dynamics", label: "Dynamics", kind: "level", needs: ["levels"], estimated: false, help: "How far peaks stand out", read: (f) => unit((f.dynamics - 3) / 18) },
  { id: "centroid", label: "Brightness of the sound", kind: "level", needs: ["levels"], estimated: false, read: (f) => f.centroid },
  { id: "flux", label: "Change", kind: "level", needs: ["tempo"], estimated: false, help: "How much new sound comes in", read: (f) => f.flux },
  { id: "beat", label: "Beat", kind: "event", needs: ["tempo"], estimated: true, read: (f) => f.beatPulse },
  { id: "onset", label: "New note or drum", kind: "event", needs: ["tempo"], estimated: true, read: (f) => f.onsetPulse },
  { id: "beat_phase", label: "Between two beats", kind: "level", needs: ["tempo"], estimated: true, read: (f) => f.beatPhase },
  { id: "tempo", label: "Tempo", kind: "level", needs: ["tempo"], estimated: true, help: "60 to 200 BPM", read: (f) => (f.bpm === null ? 0 : unit((f.bpm - 60) / 140)) },
  { id: "balance", label: "Left and right", kind: "signed", needs: ["stereo"], estimated: false, read: (f) => f.balance },
  { id: "width", label: "Stereo width", kind: "level", needs: ["stereo"], estimated: false, read: (f) => f.width },
  { id: "position", label: "Place in the song", kind: "level", needs: [], estimated: false, read: (f) => (f.duration > 0 ? unit(f.position / f.duration) : 0) },
  { id: "wave", label: "Slow wave (not the music)", kind: "level", needs: [], estimated: false, help: "Goes up and down every 12 seconds", read: (_f, m) => 0.5 - 0.5 * Math.cos((2 * Math.PI * m.time) / 12) },
];

const BY_ID = new Map(SOURCES.map((s) => [s.id, s]));

export function sourceById(id: string): AudioSource | null {
  return BY_ID.get(id) ?? null;
}

/** Turns "levels", "tempo" … into needs; adds to `into`. */
export function addNeeds(into: AnalysisNeeds, needs: readonly Need[]): AnalysisNeeds {
  for (const need of needs) into[need] = true;
  return into;
}

/** The larger of two needs, key by key. */
export function mergeNeeds(into: AnalysisNeeds, other: AnalysisNeeds): AnalysisNeeds {
  if (other.levels) into.levels = true;
  if (other.tempo) into.tempo = true;
  if (other.stereo) into.stereo = true;
  if (other.spectrum) into.spectrum = true;
  if (other.waveform) into.waveform = true;
  if (other.fftSize) into.fftSize = Math.max(into.fftSize ?? 0, other.fftSize);
  if (other.rate) into.rate = Math.max(into.rate ?? 0, other.rate);
  return into;
}
