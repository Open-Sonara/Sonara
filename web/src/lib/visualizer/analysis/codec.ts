/**
 * Analysis on the wire. Two things travel:
 * - `FrameMessage`: one live frame from the page that plays to a display, an overlay or an app (`/ws/visualizer` and
 *   BroadcastChannel). Values are bytes; a socket carries them as base64, a BroadcastChannel as typed arrays.
 * - `StoredAnalysis`: the server's envelope of a file, 20 values a second (`GET /visualizer/analysis`).
 */
import { BANDS, type AnalysisFrame } from "./frame";

export type Bytes = Uint8Array;

/** What a receiver asked for. Waveform only where the person allowed it. */
export interface FrameStreams {
  levels?: boolean;
  bands?: boolean;
  beats?: boolean;
  waveform?: boolean;
}

export const WAVE_POINTS = 256;
/** Order of the bytes in `FrameMessage.lv`. */
export const LEVEL_KEYS = ["bass", "mid", "treble", "energy", "rms", "peak", "flux", "centroid", "width", "balance", "lift", "loudness"] as const;

export interface FrameMessage<B = Bytes | string> {
  type: "frame";
  /** Counts up; a receiver drops what isn't newer. */
  n: number;
  /** Position in the track, seconds, when the frame was made. */
  p: number;
  playing: boolean;
  basis: AnalysisFrame["basis"];
  /** LEVEL_KEYS as 0–255 (balance and lift around 128, loudness −70…0 LUFS, 0 = unknown). */
  lv?: B;
  /** 32 bands, 0–255. */
  bd?: B;
  /** WAVE_POINTS samples around 128. */
  wf?: B;
  /** Beats and onsets so far, tempo × 10 (0 = unknown), confidence and phase 0–255. */
  bt?: [beats: number, onsets: number, bpm10: number, confidence: number, phase: number];
}

const byte = (x: number) => (x > 0 ? (x < 1 ? Math.round(x * 255) : 255) : 0);
const signed = (x: number) => Math.max(0, Math.min(255, Math.round(128 + x * 127)));
const unsigned = (b: number) => Math.max(-1, Math.min(1, (b - 128) / 127));

/** Packs a frame. The arrays are new: a message outlives the frame. */
export function encodeFrame(frame: AnalysisFrame, streams: FrameStreams): FrameMessage<Bytes> {
  const message: FrameMessage<Bytes> = { type: "frame", n: frame.seq, p: Math.round(frame.position * 1000) / 1000, playing: frame.playing, basis: frame.basis };
  if (streams.levels) {
    const lv = new Uint8Array(LEVEL_KEYS.length);
    lv[0] = byte(frame.bass);
    lv[1] = byte(frame.mid);
    lv[2] = byte(frame.treble);
    lv[3] = byte(frame.energy);
    lv[4] = byte(frame.rms);
    lv[5] = byte(frame.peak);
    lv[6] = byte(frame.flux);
    lv[7] = byte(frame.centroid);
    lv[8] = byte(frame.width);
    lv[9] = signed(frame.balance);
    lv[10] = signed(frame.lift);
    lv[11] = frame.loudness === null ? 0 : Math.max(1, byte((frame.loudness + 70) / 70));
    message.lv = lv;
  }
  if (streams.bands) {
    const bd = new Uint8Array(BANDS);
    for (let i = 0; i < BANDS; i += 1) bd[i] = byte(frame.bands[i]);
    message.bd = bd;
  }
  if (streams.waveform && frame.hasWaveform && frame.waveform.length) {
    const wf = new Uint8Array(WAVE_POINTS);
    const step = frame.waveform.length / WAVE_POINTS;
    for (let i = 0; i < WAVE_POINTS; i += 1) wf[i] = signed(frame.waveform[Math.floor(i * step)]);
    message.wf = wf;
  }
  if (streams.beats) message.bt = [frame.beats, frame.onsets, frame.bpm === null ? 0 : Math.round(frame.bpm * 10), byte(frame.bpmConfidence), byte(frame.beatPhase)];
  return message;
}

/** For a socket: the same message with base64 instead of typed arrays. */
export function toText(message: FrameMessage<Bytes>): FrameMessage<string> {
  const { lv, bd, wf, ...rest } = message;
  return { ...rest, ...(lv && { lv: toBase64(lv) }), ...(bd && { bd: toBase64(bd) }), ...(wf && { wf: toBase64(wf) }) };
}

/** Checks a message from outside and turns it into bytes. Null when it isn't a frame. */
export function parseFrame(data: unknown): FrameMessage<Bytes> | null {
  if (!data || typeof data !== "object") return null;
  const raw = data as Partial<FrameMessage>;
  if (raw.type !== "frame" || !finite(raw.n) || !finite(raw.p)) return null;
  const message: FrameMessage<Bytes> = { type: "frame", n: raw.n, p: Math.max(0, raw.p), playing: raw.playing === true, basis: basisOf(raw.basis) };
  const lv = bytesOf(raw.lv, LEVEL_KEYS.length);
  const bd = bytesOf(raw.bd, BANDS);
  const wf = bytesOf(raw.wf, WAVE_POINTS);
  if (lv) message.lv = lv;
  if (bd) message.bd = bd;
  if (wf) message.wf = wf;
  if (Array.isArray(raw.bt) && raw.bt.length === 5 && raw.bt.every(finite)) message.bt = raw.bt as FrameMessage["bt"];
  return message;
}

/** Writes a message into a frame (levels, bands, a coarse waveform, tempo). */
export function applyFrame(message: FrameMessage<Bytes>, frame: AnalysisFrame): void {
  const { lv, bd, wf, bt } = message;
  if (lv) {
    frame.bass = frame.bassRaw = lv[0] / 255;
    frame.mid = frame.midRaw = lv[1] / 255;
    frame.treble = frame.trebleRaw = lv[2] / 255;
    frame.energy = lv[3] / 255;
    frame.rms = lv[4] / 255;
    frame.peak = lv[5] / 255;
    frame.flux = lv[6] / 255;
    frame.centroid = lv[7] / 255;
    frame.width = lv[8] / 255;
    frame.balance = unsigned(lv[9]);
    frame.lift = unsigned(lv[10]);
    frame.loudness = lv[11] ? (lv[11] / 255) * 70 - 70 : null;
  }
  if (bd) for (let i = 0; i < BANDS; i += 1) frame.bands[i] = bd[i] / 255;
  frame.hasWaveform = Boolean(wf);
  if (wf && frame.waveform.length) {
    const step = WAVE_POINTS / frame.waveform.length;
    for (let i = 0; i < frame.waveform.length; i += 1) {
      const at = i * step;
      const j = Math.floor(at);
      const a = unsigned(wf[j]);
      frame.waveform[i] = a + (unsigned(wf[Math.min(WAVE_POINTS - 1, j + 1)]) - a) * (at - j);
    }
  }
  if (bt) {
    frame.bpm = bt[2] > 0 ? bt[2] / 10 : null;
    frame.bpmConfidence = bt[3] / 255;
    frame.beatPhase = bt[4] / 255;
  }
}

// ---------------------------------------------------------------------------------------------------------------------
// Stored analysis

export const STORED_BANDS = 16;

/** The server's envelope as it comes over the wire (base64) or decoded (bytes). Bytes are 0–255 for 0–1. */
export interface StoredAnalysis<B = Bytes> {
  version: number;
  /** Values per second (20). */
  fps: number;
  frames: number;
  /** What the envelope covers when the file is longer than the server analyses. */
  covers_ms: number;
  /** `frames × 16`: log bands 30 Hz–16 kHz on the scale of `AnalysisFrame.spectrum` (−90…−10 dB, unweighted). */
  bands: B;
  /** `frames` each: rms, balance (around 128), flux, centroid. */
  levels: B;
  balance: B;
  flux: B;
  centroid: B;
  /** LUFS as `(lufs + 70) / 70`, 0 = silence. */
  loudness: B;
  /** Seconds. */
  onsets: number[];
  /** Beat times (seconds) of the estimated grid, empty without a confident tempo. */
  beats: number[];
  bpm: number | null;
  bpm_confidence: number;
  sections: { start: number; end: number; kind: string; energy: number }[];
}

const MAX_STORED_FRAMES = 20 * 60 * 90;

/** Checks and decodes a stored analysis. Null when it can't be used. */
export function parseStored(data: unknown): StoredAnalysis | null {
  if (!data || typeof data !== "object") return null;
  const raw = data as Partial<StoredAnalysis<unknown>>;
  if (!finite(raw.fps) || raw.fps < 1 || raw.fps > 120 || !finite(raw.frames) || raw.frames < 1 || raw.frames > MAX_STORED_FRAMES) return null;
  const frames = Math.floor(raw.frames);
  const bands = bytesOf(raw.bands, frames * STORED_BANDS);
  const levels = bytesOf(raw.levels, frames);
  if (!bands || !levels) return null;
  const fill = (value: number) => new Uint8Array(frames).fill(value);
  const times = (list: unknown) =>
    Array.isArray(list)
      ? list
          .filter(finite)
          .slice(0, 100_000)
          .sort((a, b) => a - b)
      : [];
  return {
    version: finite(raw.version) ? raw.version : 0,
    fps: raw.fps,
    frames,
    covers_ms: finite(raw.covers_ms) ? raw.covers_ms : (frames / raw.fps) * 1000,
    bands,
    levels,
    balance: bytesOf(raw.balance, frames) ?? fill(128),
    flux: bytesOf(raw.flux, frames) ?? fill(0),
    centroid: bytesOf(raw.centroid, frames) ?? fill(0),
    loudness: bytesOf(raw.loudness, frames) ?? fill(0),
    onsets: times(raw.onsets),
    beats: times(raw.beats),
    bpm: finite(raw.bpm) && raw.bpm > 0 ? raw.bpm : null,
    bpm_confidence: finite(raw.bpm_confidence) ? Math.max(0, Math.min(1, raw.bpm_confidence)) : 0,
    sections: Array.isArray(raw.sections)
      ? raw.sections
          .filter((s) => Boolean(s) && finite(s.start) && finite(s.end) && typeof s.kind === "string")
          .slice(0, 200)
          .map((s) => ({ start: s.start, end: s.end, kind: s.kind.slice(0, 40), energy: finite(s.energy) ? s.energy : 0 }))
      : [],
  };
}

// ---------------------------------------------------------------------------------------------------------------------

function finite(x: unknown): x is number {
  return typeof x === "number" && Number.isFinite(x);
}

function basisOf(value: unknown): AnalysisFrame["basis"] {
  return value === "measured" || value === "stored" || value === "simulated" || value === "estimated" ? value : "none";
}

/** Exactly `length` bytes from a typed array or base64 text, or null. */
function bytesOf(value: unknown, length: number): Bytes | null {
  if (value instanceof Uint8Array) return value.length === length ? value : null;
  if (typeof value !== "string" || value.length > Math.ceil(length / 3) * 4 + 4) return null;
  try {
    const text = atob(value);
    if (text.length !== length) return null;
    const out = new Uint8Array(length);
    for (let i = 0; i < length; i += 1) out[i] = text.charCodeAt(i);
    return out;
  } catch {
    return null;
  }
}

export function toBase64(bytes: Bytes): string {
  let text = "";
  for (let i = 0; i < bytes.length; i += 4096) text += String.fromCharCode(...bytes.subarray(i, i + 4096));
  return btoa(text);
}
