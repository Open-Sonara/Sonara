/**
 * Loudness in LUFS, estimated from the spectrum (ITU-R BS.1770 weighting applied per bin, 3 seconds). Close to a meter
 * that filters the samples, but an estimate: windows overlap and the player's normalization and EQ are in it. The file's
 * own loudness is a stored number elsewhere (quality analysis); this one says how loud it is right now, before volume.
 */

/** |H|² of a biquad at a frequency (coefficients for 48 kHz). */
function response(b0: number, b1: number, b2: number, a1: number, a2: number, w: number): number {
  const c1 = Math.cos(w);
  const s1 = Math.sin(w);
  const c2 = Math.cos(2 * w);
  const s2 = Math.sin(2 * w);
  const nr = b0 + b1 * c1 + b2 * c2;
  const ni = b1 * s1 + b2 * s2;
  const dr = 1 + a1 * c1 + a2 * c2;
  const di = a1 * s1 + a2 * s2;
  return (nr * nr + ni * ni) / (dr * dr + di * di);
}

/** The K weighting (a high shelf and a high-pass filter) as a power factor per bin. */
export function kWeights(bins: number, sampleRate: number): Float32Array {
  const out = new Float32Array(bins);
  for (let i = 1; i < bins; i += 1) {
    const w = (2 * Math.PI * Math.min(23_500, (i * sampleRate) / 2 / bins)) / 48_000;
    out[i] =
      response(1.53512485958697, -2.69169618940638, 1.19839281085285, -1.69065929318241, 0.73248077421585, w) *
      response(1, -2, 1, -1.99004745483398, 0.99007225036621, w);
  }
  return out;
}

const BUCKETS = 30;
const BUCKET_S = 0.1;

/** Mean K-weighted power over the last 3 seconds. */
export class LoudnessMeter {
  private readonly power = new Float32Array(BUCKETS);
  private readonly time = new Float32Array(BUCKETS);
  private bucket = 0;

  reset(): void {
    this.power.fill(0);
    this.time.fill(0);
  }

  /** Adds a window's weighted power (sum over both channels). Returns LUFS, or null before 0.4 s and in silence. */
  push(power: number, dt: number): number | null {
    if (this.time[this.bucket] >= BUCKET_S) {
      this.bucket = (this.bucket + 1) % BUCKETS;
      this.power[this.bucket] = 0;
      this.time[this.bucket] = 0;
    }
    this.power[this.bucket] += power * dt;
    this.time[this.bucket] += dt;
    let sum = 0;
    let time = 0;
    for (let i = 0; i < BUCKETS; i += 1) {
      sum += this.power[i];
      time += this.time[i];
    }
    if (time < 0.4 || sum <= 0) return null;
    const lufs = -0.691 + 10 * Math.log10(sum / time);
    return lufs < -70 ? null : lufs;
  }
}
