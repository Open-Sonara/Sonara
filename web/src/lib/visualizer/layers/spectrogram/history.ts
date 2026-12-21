/** The last seconds of the spectrum as columns of a ring: one byte per frequency step. */
import { applyBandMap, createBandMap, type BandMap, type BandMapOptions } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";
import type { BandRange } from "../../scene/schema";

/** Columns kept, whatever time they stand for. */
export const COLUMNS = 768;
const PER_SECOND = 60;
const DB = 80;
const RELEASE_S = 0.07;

export interface HistorySettings {
  seconds: number;
  rows: number;
  range: BandRange;
  scale: NonNullable<BandMapOptions["scale"]>;
  tilt: number;
  sensitivity: number;
  floor: number;
}

export class History {
  rows = 0;
  /** The column that is being filled, and how far (0–1) time has moved into it. */
  column = 0;
  part = 0;
  /** Columns shown at a time. */
  shown = COLUMNS;
  /** Of the newest column. */
  newest: Uint8Array = new Uint8Array(0);
  private values = new Float32Array(0);
  private highest = new Float32Array(0);
  private held = new Float32Array(0);
  private map: BandMap | null = null;
  private key = "";
  private seconds = 0;

  get centers(): Float32Array {
    return this.map?.centers ?? this.values;
  }

  /** Returns true when everything starts over (other rows, other time). */
  prepare(frame: AnalysisFrame, s: HistorySettings): boolean {
    const key = `${s.rows}/${s.range.from}/${s.range.to}/${s.scale}/${s.tilt}/${frame.bins}/${frame.sampleRate}`;
    if (key !== this.key) {
      this.key = key;
      this.map = createBandMap(s.rows, frame.bins, frame.sampleRate, { from: s.range.from, to: s.range.to, scale: s.scale, tilt: s.tilt });
    }
    if (this.rows === s.rows && this.seconds === s.seconds) return false;
    this.seconds = s.seconds;
    // Not more columns than pictures were taken in that time, or some would stay empty.
    this.shown = Math.min(COLUMNS - 2, Math.round(s.seconds * PER_SECOND));
    this.column = this.part = 0;
    if (this.rows !== s.rows) {
      this.rows = s.rows;
      this.newest = new Uint8Array(s.rows);
      this.values = new Float32Array(s.rows);
      this.highest = new Float32Array(s.rows);
      this.held = new Float32Array(s.rows);
    }
    return true;
  }

  /** Takes a frame. `write` gets every column that is finished or changed, with its place in the ring. */
  step(frame: AnalysisFrame, dt: number, s: HistorySettings, write: (column: number, data: Uint8Array) => void): void {
    if (dt <= 0 || !this.map) return;
    const { values, held, highest, newest } = this;
    if (frame.hasSpectrum && frame.basis !== "none") applyBandMap(this.map, frame.spectrum, values, frame.lift + s.sensitivity / DB);
    else values.fill(0);
    const span = 1 / (1 - s.floor);
    // Up at once, down within a few frames: noise turns into an even surface instead of grain that flickers as it moves.
    const fall = 1 - Math.exp(-dt / RELEASE_S);
    for (let i = 0; i < values.length; i += 1) {
      const value = Math.min(1, Math.max(0, (values[i] - s.floor) * span));
      held[i] = value > held[i] ? value : held[i] + (value - held[i]) * fall;
      highest[i] = Math.max(highest[i], held[i]);
    }
    this.part += (dt * this.shown) / s.seconds;
    for (let i = 0; i < newest.length; i += 1) newest[i] = highest[i] * 255 + 0.5;
    write(this.column, newest);
    for (; this.part >= 1; this.part -= 1) {
      this.column = (this.column + 1) % COLUMNS;
      write(this.column, newest);
      highest.fill(0);
    }
  }
}

/** Frequencies worth a label, and where they are (0–1 from the lowest). */
export function marks(centers: Float32Array): { hz: number; at: number }[] {
  const out: { hz: number; at: number }[] = [];
  const n = centers.length;
  for (const hz of [50, 100, 200, 500, 1000, 2000, 5000, 10_000]) {
    if (hz < centers[0] || hz > centers[n - 1]) continue;
    let i = 1;
    while (i < n - 1 && centers[i] < hz) i += 1;
    out.push({ hz, at: (i - 0.5 + (hz - centers[i - 1]) / Math.max(1e-6, centers[i] - centers[i - 1]) - 0.5) / (n - 1) });
  }
  return out;
}

export const hzText = (hz: number): string => (hz >= 1000 ? `${hz / 1000} kHz` : `${hz} Hz`);
