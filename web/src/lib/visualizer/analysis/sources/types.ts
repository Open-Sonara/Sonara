import type { AnalysisFrame, Basis } from "../frame";
import type { Signal } from "../features";

/** What plays, asked every frame. The app passes `readPosition()` and friends; nothing is ever written back. */
export interface Clock {
  /** Exact seconds into the track, or null when nothing is loaded. */
  position(): number | null;
  duration(): number;
  playing(): boolean;
  rate(): number;
  trackId(): string | null;
  /**
   * False when the sound doesn't go through this page's audio graph (an embedded video, another device): then live
   * analysis would show silence, which isn't what is heard. Default true.
   */
  audible?(): boolean;
  /** Where the sound is when it isn't here; anything but null counts as not audible. For the sentence people see. */
  elsewhere?(): "embed" | "device" | null;
}

/** What a consumer reads. Nothing set means it doesn't react to sound at all, and no analysis runs for it. */
export interface AnalysisNeeds {
  spectrum?: boolean;
  waveform?: boolean;
  /** Left and right apart, balance and width. */
  stereo?: boolean;
  /** Beats, onsets, tempo. */
  tempo?: boolean;
  /** Bass, mid, treble, energy, loudness, centroid … */
  levels?: boolean;
  /** 1024–8192, a power of two. The hub uses the largest anybody asks for. */
  fftSize?: number;
  /** Analyses per second. */
  rate?: number;
  /** How calmly values fall: 1 = normal, 2 = twice as long. In time, so it looks the same at every frame rate. */
  smoothing?: number;
}

export interface ResolvedNeeds {
  fftSize: number;
  stereo: boolean;
  tempo: boolean;
  rate: number;
  smoothing: number;
}

export type SourceId = "live" | "remote" | "stored" | "demo";

/** Why there's no live analysis. The same words travel to displays (`reason` of a player's state). */
export type WhyCode = "embed" | "device" | "elsewhere" | "ios" | "no_web_audio" | "not_started" | "silent" | "failed" | "other";

export interface SourceState {
  ready: boolean;
  /** Why it isn't, for people. */
  reason: string | null;
  code?: WhyCode;
}

interface SourceBase {
  readonly id: SourceId;
  readonly basis: Basis;
  state(): SourceState;
  /** Somebody needs data: connect. Called again when needs change. */
  open(needs: ResolvedNeeds): void;
  /** Nobody does: let go of everything. */
  close(): void;
  /** Tells the hub to look at `state()` again. */
  onChange?(listener: () => void): () => void;
  /** Shows the picture later (positive) or earlier. Returns what could be done; the hub delays the rest itself. */
  setOffset?(ms: number): void;
  /** Milliseconds the source is delayed by to match what is heard, and whether it couldn't go early enough. */
  delay?(): { ms: number; clamped: boolean };
}

/** Gives windows of sound; the hub works out the features. */
export interface SignalSource extends SourceBase {
  readonly kind: "signal";
  readonly sampleRate: number;
  /** Size of the short window for onsets, or null when the main one is short enough. */
  onsetSize(needs: ResolvedNeeds): number | null;
  /** Fills `signal` for this moment. False: nothing there (not the same as silence). */
  read(signal: Signal, position: number): boolean;
}

/** Gives finished features (a stored analysis, another device). */
export interface FrameSource extends SourceBase {
  readonly kind: "frame";
  /** Beats and tempo of this source. */
  readonly beatBasis: Basis;
  /** Fills levels, bands, spectrum and events of `frame` for this position. False: nothing there. */
  read(frame: AnalysisFrame, position: number, now: number, dt: number): boolean;
}

export type AnalysisSource = SignalSource | FrameSource;
