/** The line of an oscilloscope: picks the part of the sound to show, so that it stands still and fills the picture. */
import { findTrigger, glide } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";

export const MAX_POINTS = 1024;

export interface TraceSettings {
  /** Milliseconds shown. */
  span: number;
  trigger: boolean;
  /** Scales the line so that a quiet song fills the picture like a loud one. */
  auto: boolean;
  /** 0–1. */
  smooth: number;
  stereo: boolean;
  time: number;
}

/** The slow waves: how fast each runs, and how often it swings across the picture. */
const SPEEDS = [0.9, 1.7, 2.9] as const;
const WAVES = [1.5, 3.7, 9.3] as const;
const CALM = [0.14, 0.06, 0.02] as const;

export class Trace {
  /** `count` values each, about −1…1. Without stereo both are the same list. */
  readonly left = new Float32Array(MAX_POINTS);
  readonly right = new Float32Array(MAX_POINTS);
  count = 2;
  /** 1 = the sound itself, 0 = a slow line drawn from levels alone. */
  real = -1;
  private loudest = 0.35;
  private readonly spare = new Float32Array(MAX_POINTS);
  /** How far the three slow waves have run. */
  private readonly phases = new Float64Array(3);
  private readonly sizes = new Float32Array(3);

  step(frame: AnalysisFrame, dt: number, s: TraceSettings): void {
    const has = frame.hasWaveform && frame.basis !== "none" ? 1 : 0;
    this.real = this.real < 0 ? has : this.real + (has - this.real) * glide(dt, 0.25);
    if (Math.abs(this.real - has) < 0.01) this.real = has;

    const { waveform } = frame;
    const wanted = Math.max(32, Math.min(waveform.length - 2, Math.round((s.span / 1000) * frame.sampleRate)));
    this.count = Math.min(MAX_POINTS, wanted);
    let start = Math.max(0, waveform.length - wanted - 1);
    if (this.real > 0 && s.trigger) start = Math.min(start, findTrigger(waveform, wanted));

    // The peak of a song's loud parts reaches 1; noise in a pause isn't blown up.
    this.loudest += (frame.peak - this.loudest) * glide(dt, frame.peak > this.loudest ? 0.12 : 6);
    const gain = s.auto ? 0.92 / Math.max(0.06, this.loudest) : 1;
    this.pick(s.stereo ? frame.waveformL : waveform, start, wanted, gain, this.left);
    if (s.stereo) this.pick(frame.waveformR, start, wanted, gain, this.right);
    this.soften(this.left, s.smooth);
    if (s.stereo) this.soften(this.right, s.smooth);
    if (this.real < 1) this.imagine(frame, dt, s);
    if (!s.stereo) this.right.set(this.left);
  }

  private pick(from: Float32Array, start: number, wanted: number, gain: number, to: Float32Array): void {
    const step = wanted / this.count;
    for (let i = 0; i < this.count; i += 1) {
      const at = start + i * step;
      const k = Math.floor(at);
      const a = from[k];
      to[i] = (a + (from[k + 1] - a) * (at - k)) * gain;
    }
  }

  /** Takes the hiss off a line; the ends stay where they are. */
  private soften(list: Float32Array, amount: number): void {
    const rounds = Math.round(amount * amount * 40 + amount * 4);
    const { spare, count } = this;
    for (let r = 0; r < rounds; r += 1) {
      // Wider steps every round reach further with the same work.
      const d = 1 + (r % 4);
      for (let i = 0; i < count; i += 1) spare[i] = 0.5 * list[i] + 0.25 * (list[Math.max(0, i - d)] + list[Math.min(count - 1, i + d)]);
      list.set(spare);
    }
  }

  /**
   * Without the sound's shape (a stored analysis has none): three slow waves, as large as bass, middle and treble are
   * now. It moves with the music and doesn't claim to be its waveform. Without any analysis they just swing.
   */
  private imagine(frame: AnalysisFrame, dt: number, s: TraceSettings): void {
    const { phases, sizes, count, real } = this;
    for (let k = 0; k < 3; k += 1) {
      const level = frame.basis === "none" ? CALM[k] : k === 0 ? frame.bass * 0.62 : k === 1 ? frame.mid * 0.34 : frame.treble * 0.16;
      phases[k] += dt * SPEEDS[k];
      sizes[k] += (level - sizes[k]) * (dt === 0 ? 1 : glide(dt, level > sizes[k] ? 0.05 : 0.25));
    }
    for (let i = 0; i < count; i += 1) {
      const x = i / (count - 1);
      const shape = Math.sin(Math.PI * x);
      let l = 0;
      let r = 0;
      for (let k = 0; k < 3; k += 1) {
        const turn = x * WAVES[k] * Math.PI * 2;
        l += sizes[k] * Math.sin(turn - phases[k]);
        r += sizes[k] * Math.sin(turn - phases[k] + 0.5 + k);
      }
      this.left[i] = this.left[i] * real + l * shape * (1 - real);
      if (s.stereo) this.right[i] = this.right[i] * real + r * shape * (1 - real);
    }
  }
}
