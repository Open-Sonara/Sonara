/** What the bars do, without drawing: from spectrum to heights with their own weight, peaks and trails. */
import { applyBandMap, createBandMap, type BandMap, type BandMapOptions } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";
import type { BandRange } from "../../scene/schema";

export interface Range extends BandRange {
  gain: number;
}

export interface ModelSettings {
  bars: number;
  /** Two sets of bars, left and right, instead of one for both. */
  stereo: boolean;
  range: BandRange;
  scale: NonNullable<BandMapOptions["scale"]>;
  tilt: number;
  /** dB. */
  sensitivity: number;
  /** 0–1 of the scale that isn't shown. */
  floor: number;
  /** Seconds. */
  fall: number;
  smoothing: number;
  peakHold: number;
  peakFall: number;
  /** 0–1. */
  blend: number;
  ranges: Range[] | null;
  /** 1 = nothing is analysed: a slow swell instead of the music, 0 = music. */
  rest: number;
  /** For the swell. */
  time: number;
}

const DB = 80;

export class SpectrumModel {
  bars = 0;
  /** `bars` values for left (or both), then as many for right. */
  level: Float32Array = new Float32Array(0);
  peak: Float32Array = new Float32Array(0);
  trail: Float32Array = new Float32Array(0);
  /** The largest change of the last step. */
  moved = 0;
  private goal: Float32Array = new Float32Array(0);
  private raw: Float32Array = new Float32Array(0);
  private speed: Float32Array = new Float32Array(0);
  private hold: Float32Array = new Float32Array(0);
  private peakSpeed: Float32Array = new Float32Array(0);
  private gains: Float32Array = new Float32Array(0);
  private map: BandMap | null = null;
  private range: BandRange | null = null;
  private scale = "";
  private tilt = Number.NaN;

  /** Hz in the middle of each bar. */
  get centers(): Float32Array {
    return this.map?.centers ?? this.raw;
  }

  private prepare(frame: AnalysisFrame, s: ModelSettings): void {
    if (this.bars !== s.bars) {
      this.bars = s.bars;
      const make = () => new Float32Array(s.bars * 2);
      this.level = make();
      this.peak = make();
      this.trail = make();
      this.goal = make();
      this.speed = make();
      this.hold = make();
      this.peakSpeed = make();
      this.raw = new Float32Array(s.bars);
      this.gains = new Float32Array(s.bars);
      this.map = null;
    }
    if (this.map && this.range === s.range && this.scale === s.scale && this.tilt === s.tilt && this.map.bins === frame.bins && this.map.sampleRate === frame.sampleRate) return;
    this.map = createBandMap(s.bars, frame.bins, frame.sampleRate, { from: s.range.from, to: s.range.to, scale: s.scale, tilt: s.tilt });
    this.range = s.range;
    this.scale = s.scale;
    this.tilt = s.tilt;
  }

  /** The gain of each bar; a bar belongs to the first range its middle is in. */
  private strengths(ranges: Range[] | null): void {
    const { gains, centers } = this;
    if (!ranges) return void gains.fill(1);
    for (let i = 0; i < this.bars; i += 1) {
      gains[i] = 1;
      for (const r of ranges)
        if (centers[i] >= r.from && centers[i] < r.to) {
          gains[i] = r.gain;
          break;
        }
    }
  }

  step(frame: AnalysisFrame, dt: number, s: ModelSettings): void {
    this.prepare(frame, s);
    this.strengths(s.ranges);
    this.moved = 0;
    this.channel(0, frame, s.stereo ? frame.spectrumL : frame.spectrum, dt, s);
    if (s.stereo) this.channel(1, frame, frame.spectrumR, dt, s);
  }

  private channel(channel: number, frame: AnalysisFrame, spectrum: Float32Array, dt: number, s: ModelSettings): void {
    const { bars, raw, goal, gains, level, speed, peak, hold, peakSpeed, trail } = this;
    const at = channel * bars;
    if (frame.hasSpectrum) applyBandMap(this.map!, spectrum, raw, frame.lift + s.sensitivity / DB);
    else raw.fill(0);
    const span = 1 / (1 - Math.min(0.95, s.floor));
    const spread = s.blend * s.blend * bars * 0.05;
    const reach = Math.min(12, Math.ceil(spread * 2));
    const follow = s.smoothing > 0 ? 1 - Math.exp(-dt / s.smoothing) : 1;
    // Up at once, down like a thing that drops: hits stand out, and quick ones (hats) don't make the bars flicker.
    const gravity = 2 / (s.fall * s.fall);
    const peakGravity = 2 / (s.peakFall * s.peakFall);
    const trailFall = 1 - Math.exp(-dt / (0.25 + s.fall * 0.8));
    for (let i = 0; i < bars; i += 1) {
      let value = raw[i];
      if (reach > 0) {
        let weight = 1;
        for (let k = 1; k <= reach; k += 1) {
          const w = Math.exp((-0.5 * k * k) / (spread * spread));
          value += w * (raw[Math.max(0, i - k)] + raw[Math.min(bars - 1, i + k)]);
          weight += 2 * w;
        }
        value /= weight;
      }
      value = Math.max(0, Math.min(1, (value - s.floor) * span * gains[i]));
      if (s.rest > 0) {
        // Two slow waves that cross: calm, and nothing like music.
        const x = i / bars;
        const swell = 0.1 + 0.05 * Math.sin(x * 9 - s.time * 0.5) + 0.04 * Math.sin(x * 4 + s.time * 0.33 + channel);
        value += (swell - value) * s.rest;
      }
      const j = at + i;
      goal[j] += (value - goal[j]) * follow;
      const before = level[j];
      speed[j] += gravity * dt;
      const fallen = before - speed[j] * dt;
      if (fallen <= goal[j]) speed[j] = 0;
      const next = Math.max(goal[j], fallen, 0);
      level[j] = next;

      if (next >= peak[j]) {
        peak[j] = next;
        hold[j] = s.peakHold;
        peakSpeed[j] = 0;
      } else if (hold[j] > 0) hold[j] -= dt;
      else {
        peakSpeed[j] += peakGravity * dt;
        peak[j] = Math.max(next, peak[j] - peakSpeed[j] * dt);
      }
      trail[j] = next >= trail[j] ? next : trail[j] + (next - trail[j]) * trailFall;
      this.moved = Math.max(this.moved, Math.abs(next - before), peak[j] - next > 0.001 ? 0.002 : 0, trail[j] - next > 0.004 ? 0.002 : 0);
    }
  }
}
