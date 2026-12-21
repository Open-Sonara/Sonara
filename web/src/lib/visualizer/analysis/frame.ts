/**
 * What the pictures react to: one analysis frame per rendered frame, filled by the hub (hub.ts) and shared by every
 * stage. Consumers read it and never keep or change it: the same object is filled again for the next frame, and its
 * arrays are replaced when somebody asks for a finer analysis.
 */

/**
 * Where numbers come from. `measured`: from the sound that plays right now. `estimated`: worked out from it, may be
 * wrong (beats, tempo). `stored`: from an earlier analysis of the file. `simulated`: a sample signal, never shown as
 * analysis. `none`: nothing to react to.
 */
export type Basis = "measured" | "estimated" | "stored" | "simulated" | "none";

/** Spectrum values are 0–1 for this range of decibels (full scale = 0 dB); see `spectrumToDb`. */
export const SPECTRUM_MIN_DB = -90;
export const SPECTRUM_MAX_DB = -10;

/** Display bands: 32, log-spaced over this range. */
export const BANDS = 32;
export const MIN_HZ = 30;
export const MAX_HZ = 16_000;

export interface AnalysisFrame {
  /** Where levels, spectrum and waveform come from. */
  basis: Basis;
  /** Where beats and tempo come from. Live ones are always `estimated`. */
  beatBasis: Basis;
  /** Counts analysed frames. */
  seq: number;
  /** Seconds into the track, its length, whether it plays and how fast. */
  position: number;
  duration: number;
  playing: boolean;
  rate: number;
  trackId: string | null;

  /** Bins of `spectrum`; bin i is at `i * sampleRate / (2 * bins)` Hz. */
  bins: number;
  sampleRate: number;
  /** 0–1 per linear bin (decibels, SPECTRUM_MIN_DB…SPECTRUM_MAX_DB). Without stereo, L and R are the same array. */
  spectrum: Float32Array;
  spectrumL: Float32Array;
  spectrumR: Float32Array;
  /** −1…1, the newest samples. Without stereo, L and R are the same array. */
  waveform: Float32Array;
  waveformL: Float32Array;
  waveformR: Float32Array;
  hasSpectrum: boolean;
  hasStereo: boolean;
  hasWaveform: boolean;

  /** 32 log-spaced bands from 30 Hz to 16 kHz, 0–1, smoothed and weighted for display (+3 dB per octave). */
  bands: Float32Array;
  /** Add this to a spectrum or band value so that quiet songs fill the picture too. Glides. */
  lift: number;

  /** 0–1 with adaptive gain: about 1 at this song's loudest moments. */
  bass: number;
  mid: number;
  treble: number;
  /** The same without adaptive gain (0–1 over 60 dB). */
  bassRaw: number;
  midRaw: number;
  trebleRaw: number;
  /** 0–1 linear, of the newest window. */
  rms: number;
  peak: number;
  /** Short-term loudness in LUFS, estimated from the spectrum (K-weighted, 3 s), or null. */
  loudness: number | null;
  /** `rms` with adaptive gain, 0–1. */
  energy: number;
  /** −1 (left) … 1 (right). */
  balance: number;
  /** 0 (mono) … 1. */
  width: number;
  /** Peak above average over the last 3 seconds, in dB. */
  dynamics: number;
  /** Where the sound's weight lies, 0 (30 Hz) … 1 (16 kHz), on a log scale. */
  centroid: number;
  /** How much the spectrum rises, 0–1, relative to this song. */
  flux: number;

  /** True for exactly one analysed frame. Consumers that skip frames compare `beats` / `onsets` instead. */
  onset: boolean;
  beat: boolean;
  onsets: number;
  beats: number;
  /** 1 at a beat or onset, falling to 0. */
  onsetPulse: number;
  beatPulse: number;
  /** 0–1 between two beats, 0 without a known tempo. */
  beatPhase: number;
  bpm: number | null;
  /** 0–1. Below 0.35 beats follow strong bass onsets instead of a tempo. */
  bpmConfidence: number;
  /** From a timeline or a stored analysis. */
  section: { kind: string; index: number; basis: Basis } | null;
}

const EMPTY = new Float32Array(0);

/** A silent frame. `fftSize` sizes the spectrum (half as many bins) and the waveform. */
export function createFrame(fftSize = 2048, stereo = false): AnalysisFrame {
  const frame: AnalysisFrame = {
    basis: "none",
    beatBasis: "none",
    seq: 0,
    position: 0,
    duration: 0,
    playing: false,
    rate: 1,
    trackId: null,
    bins: 0,
    sampleRate: 48_000,
    spectrum: EMPTY,
    spectrumL: EMPTY,
    spectrumR: EMPTY,
    waveform: EMPTY,
    waveformL: EMPTY,
    waveformR: EMPTY,
    hasSpectrum: false,
    hasStereo: false,
    hasWaveform: false,
    bands: new Float32Array(BANDS),
    lift: 0,
    bass: 0,
    mid: 0,
    treble: 0,
    bassRaw: 0,
    midRaw: 0,
    trebleRaw: 0,
    rms: 0,
    peak: 0,
    loudness: null,
    energy: 0,
    balance: 0,
    width: 0,
    dynamics: 0,
    centroid: 0,
    flux: 0,
    onset: false,
    beat: false,
    onsets: 0,
    beats: 0,
    onsetPulse: 0,
    beatPulse: 0,
    beatPhase: 0,
    bpm: null,
    bpmConfidence: 0,
    section: null,
  };
  sizeFrame(frame, fftSize, stereo);
  return frame;
}

/** The longest waveform a frame carries; more samples than this don't show. */
export const MAX_WAVEFORM = 2048;

/** Gives the frame arrays for this analysis size. Only called when needs change, never per frame. */
export function sizeFrame(frame: AnalysisFrame, fftSize: number, stereo: boolean): void {
  const bins = fftSize / 2;
  const samples = Math.min(fftSize, MAX_WAVEFORM);
  if (frame.spectrum.length !== bins) frame.spectrum = new Float32Array(bins);
  if (frame.waveform.length !== samples) frame.waveform = new Float32Array(samples);
  if (stereo) {
    if (frame.spectrumL === frame.spectrum || frame.spectrumL.length !== bins) {
      frame.spectrumL = new Float32Array(bins);
      frame.spectrumR = new Float32Array(bins);
    }
    if (frame.waveformL === frame.waveform || frame.waveformL.length !== samples) {
      frame.waveformL = new Float32Array(samples);
      frame.waveformR = new Float32Array(samples);
    }
  } else {
    frame.spectrumL = frame.spectrumR = frame.spectrum;
    frame.waveformL = frame.waveformR = frame.waveform;
  }
  frame.bins = bins;
}

/** A spectrum value (0–1) as decibels below full scale. */
export function spectrumToDb(value: number): number {
  return SPECTRUM_MIN_DB + value * (SPECTRUM_MAX_DB - SPECTRUM_MIN_DB);
}

export function dbToSpectrum(db: number): number {
  const value = (db - SPECTRUM_MIN_DB) / (SPECTRUM_MAX_DB - SPECTRUM_MIN_DB);
  return value > 0 ? (value < 1 ? value : 1) : 0;
}

const SCALARS = [
  "basis",
  "beatBasis",
  "seq",
  "position",
  "duration",
  "playing",
  "rate",
  "trackId",
  "sampleRate",
  "hasSpectrum",
  "hasStereo",
  "hasWaveform",
  "lift",
  "bass",
  "mid",
  "treble",
  "bassRaw",
  "midRaw",
  "trebleRaw",
  "rms",
  "peak",
  "loudness",
  "energy",
  "balance",
  "width",
  "dynamics",
  "centroid",
  "flux",
  "onset",
  "beat",
  "onsets",
  "beats",
  "onsetPulse",
  "beatPulse",
  "beatPhase",
  "bpm",
  "bpmConfidence",
  "section",
] as const satisfies readonly (keyof AnalysisFrame)[];

/** Copies everything but the arrays. */
export function copyScalars(from: AnalysisFrame, to: AnalysisFrame): void {
  const target = to as unknown as Record<string, unknown>;
  for (let i = 0; i < SCALARS.length; i += 1) target[SCALARS[i]] = from[SCALARS[i]];
}

/** Lets `to` show the same arrays as `from` (no copy): for a stage's own view of the shared frame. */
export function shareArrays(from: AnalysisFrame, to: AnalysisFrame): void {
  to.bins = from.bins;
  to.spectrum = from.spectrum;
  to.spectrumL = from.spectrumL;
  to.spectrumR = from.spectrumR;
  to.waveform = from.waveform;
  to.waveformL = from.waveformL;
  to.waveformR = from.waveformR;
  to.bands = from.bands;
}

/** Copies values and arrays. Both frames must have the same sizes (`sizeFrame`). */
export function copyFrame(from: AnalysisFrame, to: AnalysisFrame): void {
  copyScalars(from, to);
  to.spectrum.set(from.spectrum);
  to.waveform.set(from.waveform);
  if (to.spectrumL !== to.spectrum) {
    to.spectrumL.set(from.spectrumL);
    to.spectrumR.set(from.spectrumR);
  }
  if (to.waveformL !== to.waveform) {
    to.waveformL.set(from.waveformL);
    to.waveformR.set(from.waveformR);
  }
  to.bands.set(from.bands);
}
