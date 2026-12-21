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
  /** When it was made, milliseconds of a clock both sides know (the server's), so that a receiver can even out the way. */
  at?: number;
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
  if (finite(raw.at)) message.at = raw.at;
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
  blendFrames(message, message, 0, frame);
}

const mix = (a: Bytes, b: Bytes, i: number, t: number) => (a[i] + (b[i] - a[i]) * t) / 255;
const mixAround = (a: Bytes, b: Bytes, i: number, t: number) => unsigned(a[i] + (b[i] - a[i]) * t);

/** The moment between two messages: `t` 0 is all `a`, 1 all `b`. What can't be mixed (waveform, tempo) comes from `a`. */
export function blendFrames(a: FrameMessage<Bytes>, b: FrameMessage<Bytes>, t: number, frame: AnalysisFrame): void {
  const { lv, bd, wf, bt } = a;
  if (lv) {
    const to = b.lv ?? lv;
    frame.bass = frame.bassRaw = mix(lv, to, 0, t);
    frame.mid = frame.midRaw = mix(lv, to, 1, t);
    frame.treble = frame.trebleRaw = mix(lv, to, 2, t);
    frame.energy = mix(lv, to, 3, t);
    frame.rms = mix(lv, to, 4, t);
    frame.peak = mix(lv, to, 5, t);
    frame.flux = mix(lv, to, 6, t);
    frame.centroid = mix(lv, to, 7, t);
    frame.width = mix(lv, to, 8, t);
    frame.balance = mixAround(lv, to, 9, t);
    frame.lift = mixAround(lv, to, 10, t);
    frame.loudness = lv[11] ? (lv[11] / 255) * 70 - 70 : null;
  }
  if (bd) for (let i = 0; i < BANDS; i += 1) frame.bands[i] = mix(bd, b.bd ?? bd, i, t);
  frame.hasWaveform = Boolean(wf);
  if (wf && frame.waveform.length) {
    const step = WAVE_POINTS / frame.waveform.length;
    for (let i = 0; i < frame.waveform.length; i += 1) {
      const at = i * step;
      const j = Math.floor(at);
      const from = unsigned(wf[j]);
      frame.waveform[i] = from + (unsigned(wf[Math.min(WAVE_POINTS - 1, j + 1)]) - from) * (at - j);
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
  /** Up to here there is an analysis; less than the song when it's longer than the server analyses. */
  covers_ms: number;
  /** `frames × 16`: log bands 30 Hz–16 kHz on the scale of `AnalysisFrame.spectrum` (−90…−10 dB, unweighted). */
  bands: B;
  /** `frames` each. Rms and the largest sample as square roots (quiet music would have five steps otherwise). */
  levels: B;
  peaks?: B;
  /** Balance (around 128), width, flux, centroid. */
  balance: B;
  width?: B;
  flux: B;
  centroid: B;
  /** LUFS as `(lufs + 70) / 70`, 0 = unknown. */
  loudness: B;
  /** Seconds, ascending. */
  onsets: number[];
  /** One per onset: 255 = as strong as this song's strongest. */
  onset_levels?: B;
  /** Beat times (seconds) of the estimated grid, empty without a confident tempo. */
  beats: number[];
  bpm: number | null;
  bpm_confidence: number;
  sections: { start: number; end: number; kind: string; energy: number; confidence?: number }[];
}

const MAX_STORED_FRAMES = 20 * 60 * 90;
const STORED_FORMAT = "sonara.visualizer.analysis";
/** The shape this file reads. A newer one may mean something else by the same names. */
const STORED_VERSION = 1;

/** Checks and decodes a stored analysis. Null when it can't be used. */
export function parseStored(data: unknown): StoredAnalysis | null {
  if (!data || typeof data !== "object") return null;
  const raw = data as Partial<StoredAnalysis<unknown>> & { format?: unknown };
  if (raw.format !== undefined && raw.format !== STORED_FORMAT) return null;
  if (finite(raw.version) && raw.version > STORED_VERSION) return null;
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
  const peaks = bytesOf(raw.peaks, frames);
  const width = bytesOf(raw.width, frames);
  const onsets = times(raw.onsets);
  // Strengths belong to the onsets in their order: with one missing or moved they'd say something about another.
  const onsetLevels = Array.isArray(raw.onsets) && raw.onsets.every((t, i) => t === onsets[i]) ? bytesOf(raw.onset_levels, onsets.length) : null;
  return {
    version: finite(raw.version) ? raw.version : 0,
    fps: raw.fps,
    frames,
    covers_ms: finite(raw.covers_ms) ? raw.covers_ms : (frames / raw.fps) * 1000,
    bands,
    levels,
    ...(peaks && { peaks }),
    ...(width && { width }),
    balance: bytesOf(raw.balance, frames) ?? fill(128),
    flux: bytesOf(raw.flux, frames) ?? fill(0),
    centroid: bytesOf(raw.centroid, frames) ?? fill(0),
    loudness: bytesOf(raw.loudness, frames) ?? fill(0),
    onsets,
    ...(onsetLevels && { onset_levels: onsetLevels }),
    beats: times(raw.beats),
    bpm: finite(raw.bpm) && raw.bpm > 0 ? raw.bpm : null,
    bpm_confidence: finite(raw.bpm_confidence) ? Math.max(0, Math.min(1, raw.bpm_confidence)) : 0,
    sections: Array.isArray(raw.sections)
      ? raw.sections
          .filter((s) => Boolean(s) && finite(s.start) && finite(s.end) && typeof s.kind === "string")
          .slice(0, 200)
          .map((s) => ({ start: s.start, end: s.end, kind: s.kind.slice(0, 40), energy: finite(s.energy) ? s.energy : 0, ...(finite(s.confidence) && { confidence: s.confidence }) }))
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
