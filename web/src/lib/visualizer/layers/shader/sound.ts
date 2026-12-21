/**
 * The sound as shaders from elsewhere expect it: what a browser's AnalyserNode gives (bytes for −100 … −30 dB, smoothed
 * by 0.8 per frame at 60 Hz, 2048 samples), 512 frequencies up to 11 kHz, and 512 samples around the middle 0.5.
 */
import { applyBandMap, createBandMap, findTrigger, glide, type BandMap } from "../../analysis/features";
import { spectrumToDb, type AnalysisFrame } from "../../analysis/frame";

export const SOUND_WIDTH = 512;
const TOP_HZ = (SOUND_WIDTH * 44_100) / 2048;
const LEAST_DB = -100;
const RANGE_DB = 70;
/** A full-scale tone is 0 dB for us and 0.42 / 2 there (their window and scaling). */
const OFFSET_DB = 20 * Math.log10(0.21);
/** 0.8 per 1/60 s. */
const TAU = -1 / 60 / Math.log(0.8);

/** One channel's spectrum. */
export class ToyLevels {
  /** 0–1. */
  readonly values = new Float32Array(SOUND_WIDTH);
  private readonly amplitudes = new Float32Array(SOUND_WIDTH);
  private readonly line = new Float32Array(SOUND_WIDTH);
  private map: BandMap | null = null;

  update(frame: AnalysisFrame, spectrum: Float32Array, dt: number): void {
    const { line, amplitudes, values } = this;
    if (frame.hasSpectrum) {
      if (!this.map || this.map.bins !== frame.bins || this.map.sampleRate !== frame.sampleRate) this.map = createBandMap(SOUND_WIDTH, frame.bins, frame.sampleRate, { from: 1, to: TOP_HZ, scale: "linear", tilt: 0 });
      applyBandMap(this.map, spectrum, line);
    } else fromBands(frame, line);
    const k = glide(dt, TAU);
    for (let i = 0; i < SOUND_WIDTH; i += 1) {
      const now = line[i] <= 0 ? 0 : 10 ** ((spectrumToDb(line[i]) + OFFSET_DB) / 20);
      amplitudes[i] += (now - amplitudes[i]) * k;
      const db = amplitudes[i] > 1e-6 ? 20 * Math.log10(amplitudes[i]) : LEAST_DB;
      const value = (db - LEAST_DB) / RANGE_DB;
      values[i] = value > 0 ? (value < 1 ? value : 1) : 0;
    }
  }
}

/** Another device sends bands only: bars by octave, laid out by frequency, without the weighting for display. */
function fromBands(frame: AnalysisFrame, out: Float32Array): void {
  const { bands } = frame;
  const octaves = Math.log2(16_000 / 30);
  for (let i = 0; i < out.length; i += 1) {
    const hz = ((i + 0.5) / out.length) * TOP_HZ;
    const at = Math.max(0, Math.min(bands.length - 1, (Math.log2(Math.max(30, hz) / 30) / octaves) * bands.length - 0.5));
    const j = Math.floor(at);
    const value = bands[j] + (bands[Math.min(bands.length - 1, j + 1)] - bands[j]) * (at - j);
    out[i] = value > 0 ? Math.max(0, value - (3 / 80) * Math.log2(hz / 1000)) : 0;
  }
}

/** 512 samples, 0–1 with silence at 0.5, held still at a rising edge. */
export function toyWave(frame: AnalysisFrame, wave: Float32Array, out: Float32Array): void {
  const start = frame.hasWaveform ? Math.min(findTrigger(frame.waveform, SOUND_WIDTH), Math.max(0, wave.length - SOUND_WIDTH)) : 0;
  for (let i = 0; i < SOUND_WIDTH; i += 1) out[i] = frame.hasWaveform ? 0.5 + 0.5 * Math.max(-1, Math.min(1, wave[start + i] ?? 0)) : 0.5;
}

/** 256 × 256 random colors. Green is red 37 to the right and 17 up: shaders read two layers of noise at once that way. */
export function toyNoise(size = 256): Uint8Array {
  const plain = new Uint8Array(size * size);
  const blue = new Uint8Array(size * size);
  let seed = 90_001;
  const next = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 24) & 255;
  };
  for (let i = 0; i < plain.length; i += 1) {
    plain[i] = next();
    blue[i] = next();
  }
  const out = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y += 1)
    for (let x = 0; x < size; x += 1) {
      const at = y * size + x;
      // red(p) = green(p + (37, 17)), so mix(green, red, f) goes from one layer to the next.
      out[at * 4] = plain[((y + 17) % size) * size + ((x + 37) % size)];
      out[at * 4 + 1] = plain[at];
      out[at * 4 + 2] = blue[((y + 17) % size) * size + ((x + 37) % size)];
      out[at * 4 + 3] = blue[at];
    }
  return out;
}
