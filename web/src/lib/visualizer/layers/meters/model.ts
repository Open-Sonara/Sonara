/**
 * What the meters read, and how fast they move. Levels are decibels below full scale as audio meters count them: a
 * sine wave that just fits is 0 dB, so an RMS value is multiplied by √2.
 */
import type { AnalysisFrame } from "../../analysis/frame";

export const SILENT_DB = -90;

export const toDb = (linear: number): number => (linear > 3.2e-5 ? 20 * Math.log10(linear) : SILENT_DB);

/** Levels of left, right and both together, from the sound itself or from what a stored analysis knows. */
export class Levels {
  /** Left, right, both: RMS and peak, linear. */
  readonly rms = new Float32Array(3);
  readonly peak = new Float32Array(3);
  /** −1 (opposite) … 1 (the same), and whether there is anything to compare. */
  correlation = 0;
  known = false;
  private ll = 0;
  private rr = 0;
  private lr = 0;

  read(frame: AnalysisFrame, dt: number): void {
    const { rms, peak } = this;
    const ease = 1 - Math.exp(-dt / 0.35);
    if (frame.basis === "none") {
      rms.fill(0);
      peak.fill(0);
      this.ll -= this.ll * ease;
      this.rr -= this.rr * ease;
      this.lr -= this.lr * ease;
      this.known = false;
      return;
    }
    if (frame.hasWaveform) {
      const l = frame.waveformL;
      const r = frame.waveformR;
      // At least 20 ms, or a deep note would show its own waves; peaks only from what is new.
      const wide = Math.min(l.length, Math.max(1024, Math.round(dt * frame.sampleRate)));
      const fresh = l.length - Math.min(l.length, Math.max(256, Math.round(dt * frame.sampleRate) + 64));
      let ll = 0;
      let rr = 0;
      let lr = 0;
      let lp = 0;
      let rp = 0;
      for (let i = l.length - wide; i < l.length; i += 1) {
        const a = l[i];
        const b = r[i];
        ll += a * a;
        rr += b * b;
        lr += a * b;
        if (i < fresh) continue;
        if (a > lp || -a > lp) lp = Math.abs(a);
        if (b > rp || -b > rp) rp = Math.abs(b);
      }
      rms[0] = Math.sqrt(ll / wide);
      rms[1] = Math.sqrt(rr / wide);
      peak[0] = lp;
      peak[1] = rp;
      this.ll += (ll / wide - this.ll) * ease;
      this.rr += (rr / wide - this.rr) * ease;
      this.lr += (lr / wide - this.lr) * ease;
    } else {
      // Balance b and width w as the extractor defines them, solved for the sides.
      const b = Math.max(-0.98, Math.min(0.98, frame.balance));
      const k = frame.rms / Math.sqrt(1 + b * b);
      const top = frame.peak / (1 + Math.abs(b));
      rms[0] = k * (1 - b);
      rms[1] = k * (1 + b);
      peak[0] = top * (1 - b);
      peak[1] = top * (1 + b);
      const alike = Math.max(-1, Math.min(1, ((1 - frame.width) * (1 + b * b)) / (1 - b * b)));
      this.ll += (rms[0] * rms[0] - this.ll) * ease;
      this.rr += (rms[1] * rms[1] - this.rr) * ease;
      this.lr += (rms[0] * rms[1] * alike - this.lr) * ease;
    }
    rms[2] = Math.sqrt((rms[0] * rms[0] + rms[1] * rms[1]) / 2);
    peak[2] = Math.max(peak[0], peak[1]);
    const power = Math.sqrt(this.ll * this.rr);
    this.known = power > 1e-8;
    this.correlation = this.known ? Math.max(-1, Math.min(1, this.lr / power)) : 0;
  }

  /** −1 (only left) … 1 (only right), over about a third of a second. */
  get balance(): number {
    const l = Math.sqrt(this.ll);
    const r = Math.sqrt(this.rr);
    return l + r > 1e-4 ? (r - l) / (l + r) : 0;
  }
}

/** Where 0 VU is on a needle's way. */
const AT_ZERO = 10 ** (-3 / 20);

/** A VU meter's needle follows the voltage: 0 at rest, 1 at +3 VU. */
export const deflection = (vu: number): number => (vu <= SILENT_DB ? 0 : AT_ZERO * 10 ** (vu / 20));

/**
 * The movement of a VU meter (IEC 60268-17): 99 % of a step after 300 ms, then 1 to 1.5 % too far. A spring with a
 * damper, in steps small enough to be the same at every frame rate.
 */
const SPRING = 13.5;
const DAMPING = 0.81;
const STEP = 1 / 480;

export class Ballistics {
  value = 0;
  private speed = 0;
  private left = 0;

  /** `max`: the stop at the end of the way. */
  step(goal: number, dt: number, max = 1.05): number {
    this.left += dt;
    while (this.left >= STEP) {
      this.left -= STEP;
      this.speed += ((goal - this.value) * SPRING * SPRING - 2 * DAMPING * SPRING * this.speed) * STEP;
      this.value += this.speed * STEP;
      if (this.value < 0 || this.value > max) {
        this.value = Math.max(0, Math.min(max, this.value));
        this.speed = 0;
      }
    }
    return this.value;
  }
}

/** Up at once (peaks are over before eyes see them), down by so many decibels a second; and the highest one, for a while. */
export class PeakHold {
  value = SILENT_DB;
  held = SILENT_DB;
  private age = 0;

  step(db: number, dt: number, fall: number, hold: number): void {
    this.value = Math.max(db, this.value - fall * dt, SILENT_DB);
    this.age += dt;
    if (this.value >= this.held) {
      this.held = this.value;
      this.age = 0;
    } else if (this.age > hold) this.held = Math.max(this.value, this.held - 24 * dt);
  }
}

/** The level a song keeps coming back to at its loud moments, in dB: 0 VU when the meter sets itself. */
export class SongLevel {
  value = -18;

  step(db: number, dt: number): number {
    if (db > -60) {
      if (db > this.value) this.value += (db - this.value) * (1 - Math.exp(-dt / 0.5));
      else this.value -= Math.min(this.value - db, 0.7 * dt);
    }
    this.value = Math.max(-48, this.value);
    return this.value;
  }
}

export interface Mark {
  /** 0–1 along the scale. */
  at: number;
  text: string;
  /** Beyond it the scale is in the loud end's color. */
  loud?: boolean;
}
export interface Scale {
  low: number;
  high: number;
  /** Where the loud end begins, 0–1; 1 = there is none. */
  zone: number;
  /** Goes both ways from the middle. */
  middle: boolean;
  marks: readonly Mark[];
  unit: string;
}

const signed = (n: number): string => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");

function scale(low: number, high: number, zone: number | null, values: readonly number[], unit: string, plus = false): Scale {
  const at = (v: number) => (v - low) / (high - low);
  return { low, high, zone: zone === null ? 1 : at(zone), middle: false, unit, marks: values.map((v) => ({ at: at(v), text: plus ? signed(v) : v < 0 ? `−${-v}` : String(v), loud: zone !== null && v >= zone })) };
}

export const SCALES = {
  bar: scale(-30, 6, 0, [-30, -20, -10, -5, 0, 3, 6], "VU", true),
  peaks: scale(-54, 0, -6, [-50, -40, -30, -20, -12, -6, 0], "dBFS"),
  loudness: scale(-40, 0, null, [-40, -30, -23, -18, -14, -9, -5], "LUFS"),
  correlation: { low: -1, high: 1, zone: 1, middle: true, unit: "", marks: [{ at: 0, text: "−1" }, { at: 0.25, text: "" }, { at: 0.5, text: "0" }, { at: 0.75, text: "" }, { at: 1, text: "+1" }] },
  balance: { low: -1, high: 1, zone: 1, middle: true, unit: "", marks: [{ at: 0, text: "L" }, { at: 0.25, text: "" }, { at: 0.5, text: "0" }, { at: 0.75, text: "" }, { at: 1, text: "R" }] },
} as const satisfies Record<string, Scale>;

/** The needle's scale: the numbers a VU meter has. */
export const VU_MARKS: readonly { vu: number; text: string }[] = [-20, -10, -7, -5, -3, -2, -1, 0, 1, 2, 3].map((vu) => ({ vu, text: String(Math.abs(vu)) }));

export const onScale = (value: number, { low, high }: Pick<Scale, "low" | "high">): number => Math.max(0, Math.min(1, (value - low) / (high - low)));
