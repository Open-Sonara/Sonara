/**
 * Onsets and tempo while the music plays: estimates, and called that everywhere they're shown.
 *
 * Onsets: the rise of the log spectrum (spectral flux) against its own recent past, after Böck, Krebs and Schedl
 * (ISMIR 2012). Tempo: the autocorrelation of 8 seconds of flux, 60–200 BPM, with a mild preference for 120 and a check
 * for half and double. The beat's phase comes from the same curve and is corrected in small steps, so beats don't jump.
 * The work is spread over frames; nothing is allocated after construction.
 */
import { createBandMap } from "./features";

export const MIN_BPM = 60;
export const MAX_BPM = 200;

/** Below this confidence there's no tempo to follow. */
export const TEMPO_LOCK = 0.35;

const FLUX_BANDS = 24;
/** Values per second of the onset curve. */
const GRID = 100;
const WINDOW = 8 * GRID;
const MIN_LAG = Math.floor((60 / MAX_BPM) * GRID);
const MAX_LAG = Math.ceil((60 / MIN_BPM) * GRID);
const MULTIPLES = 4;
const LAGS = MAX_LAG * MULTIPLES + 2;
/** Frames one autocorrelation is spread over. */
const SLICES = 24;
const HISTORY = 32;

export class TempoTracker {
  /** Set by `push`: this frame is an onset. */
  onset = false;
  /** Set by `advance` or `push`: this frame is a beat. */
  beat = false;
  bpm: number | null = null;
  confidence = 0;
  /** 0–1 between two beats. */
  phase = 0;
  /** The rise of the spectrum relative to this song, 0–1. */
  flux = 0;

  private readonly previous = new Float32Array(FLUX_BANDS);
  private edges: Float32Array = new Float32Array(FLUX_BANDS + 1);
  private bins = 0;
  private sampleRate = 0;
  private wait = 0;
  private reference = 0;
  private lowReference = 0;
  private readonly recent = new Float32Array(HISTORY);
  private readonly recentAge = new Float32Array(HISTORY);
  private recentAt = 0;
  private sinceOnset = 1;
  private sinceBeat = 1;
  private warmup = 0.3;

  private readonly ring = new Float32Array(WINDOW);
  private readonly line = new Float32Array(WINDOW);
  private readonly correlation = new Float32Array(LAGS);
  private write = 0;
  private filled = 0;
  private cell = 0;
  private cellSum = 0;
  private slice = 0;
  private zeroLag = 0;
  private lineLength = 0;
  /** Grid cells written since the snapshot `line` was taken. */
  private sinceLine = 0;
  private candidate = 0;
  private agreed = 0;
  private strays = 0;

  /** After a seek or a cut: what was heard before says nothing about now. */
  reset(): void {
    this.onset = this.beat = false;
    this.bpm = null;
    this.confidence = 0;
    this.phase = 0;
    this.flux = 0;
    this.previous.fill(0);
    this.recent.fill(0);
    this.ring.fill(0);
    this.write = this.filled = this.slice = 0;
    this.cell = this.cellSum = 0;
    this.candidate = this.agreed = this.strays = 0;
    this.reference = this.lowReference = 0;
    this.warmup = 0.3;
    this.sinceOnset = this.sinceBeat = 1;
  }

  /** After a crossfade or gapless change: keep going, but let the new song win sooner. */
  soften(): void {
    this.confidence *= 0.6;
    this.agreed = 0;
    this.filled = Math.min(this.filled, 3 * GRID);
  }

  private prepare(bins: number, sampleRate: number): void {
    if (bins === this.bins && sampleRate === this.sampleRate) return;
    this.bins = bins;
    this.sampleRate = sampleRate;
    const edges = createBandMap(FLUX_BANDS, bins, sampleRate).edges;
    // Low bands can be narrower than a bin: give each its own, or the bass would count many times.
    edges[0] = Math.max(1, Math.round(edges[0]));
    for (let i = 1; i <= FLUX_BANDS; i += 1) edges[i] = Math.max(edges[i - 1] + 1, Math.round(edges[i]));
    this.edges = edges;
    this.previous.fill(0);
    this.warmup = Math.max(this.warmup, 0.1);
  }

  /** Takes a short window's spectrum (dB per bin; `dbR` the same array for mono). `dt`: seconds since the last call. */
  push(dbL: Float32Array, dbR: Float32Array, sampleRate: number, dt: number): void {
    this.onset = false;
    this.prepare(dbL.length, sampleRate);
    this.wait += dt;
    this.sinceOnset += dt;
    // At high frame rates windows barely differ: compare at most every 9 ms.
    if (this.wait < 0.009) return;
    const hop = Math.min(0.1, this.wait);
    this.wait = 0;

    let low = 0;
    let rest = 0;
    const stereo = dbL !== dbR;
    for (let b = 0; b < FLUX_BANDS; b += 1) {
      const from = this.edges[b];
      const to = Math.min(dbL.length, this.edges[b + 1]);
      let sum = 0;
      for (let i = from; i < to; i += 1) {
        sum += amplitude(dbL[i]);
        if (stereo) sum += amplitude(dbR[i]);
      }
      const value = Math.log10(1 + (1000 * sum) / (Math.max(1, to - from) * (stereo ? 2 : 1)));
      const rise = value - this.previous[b];
      this.previous[b] = value;
      if (rise > 0) {
        if (b < 6) low += rise;
        else rest += rise;
      }
    }
    if (this.warmup > 0) {
      // The first windows after a start or seek rise from nothing: that isn't an onset.
      this.warmup -= hop;
      this.feed(0, hop);
      return;
    }
    // The drums that carry the beat are mostly low; hats alone shouldn't double the tempo.
    const value = low * 1.6 + rest * 0.55;
    this.reference = Math.max(value, this.reference * Math.exp(-hop / 5), 0.25);
    this.lowReference = Math.max(low, this.lowReference * Math.exp(-hop / 5), 0.12);
    this.flux = Math.min(1, value / this.reference);

    let mean = 0;
    let count = 0;
    let highest = 0;
    for (let i = 0; i < HISTORY; i += 1) {
      this.recentAge[i] += hop;
      if (this.recentAge[i] > 0.2) continue;
      mean += this.recent[i];
      count += 1;
      if (this.recentAge[i] <= 0.04 && this.recent[i] > highest) highest = this.recent[i];
    }
    mean = count ? mean / count : 0;
    this.onset = value >= highest && value > mean * 1.35 + this.reference * 0.14 && this.sinceOnset > 0.07;
    if (this.onset) this.sinceOnset = 0;
    this.recent[this.recentAt] = value;
    this.recentAge[this.recentAt] = 0;
    this.recentAt = (this.recentAt + 1) % HISTORY;

    this.feed(value, hop);
    // Without a tempo, a strong bass onset is the best guess at a beat.
    if (this.onset && this.confidence < TEMPO_LOCK && low > this.lowReference * 0.45 && this.sinceBeat > 0.28) this.strike();
  }

  /** Moves the beat's phase. Call once per frame after `push`; `playing` frames only. */
  advance(dt: number): void {
    this.sinceBeat += dt;
    if (this.bpm === null || this.confidence < TEMPO_LOCK) return;
    this.phase += (dt * this.bpm) / 60;
    if (this.phase >= 1) {
      this.phase -= Math.floor(this.phase);
      // A phase correction right after a beat must not give a second one.
      if (this.sinceBeat > 30 / this.bpm) this.strike();
    }
  }

  private strike(): void {
    this.beat = true;
    this.sinceBeat = 0;
  }

  /** Writes flux onto the even grid (a frame's rise belongs to the time since the last frame) and correlates a slice. */
  private feed(value: number, hop: number): void {
    let left = hop * GRID;
    const density = value / Math.max(1, left);
    while (left > 0) {
      const part = Math.min(left, 1 - this.cell);
      this.cell += part;
      this.cellSum += part * density;
      left -= part;
      if (this.cell < 1 - 1e-6) continue;
      this.ring[this.write] = this.cellSum;
      this.write = (this.write + 1) % WINDOW;
      this.filled = Math.min(WINDOW, this.filled + 1);
      this.sinceLine += 1;
      this.cell = 0;
      this.cellSum = 0;
    }
    if (this.filled >= 2.5 * GRID) this.correlate();
  }

  private correlate(): void {
    if (this.slice === 0) this.snapshot();
    const first = MIN_LAG - 1;
    const total = LAGS - first;
    const from = first + Math.floor((total * this.slice) / SLICES);
    const to = first + Math.floor((total * (this.slice + 1)) / SLICES);
    const n = this.lineLength;
    for (let lag = from; lag < to; lag += 1) {
      if (n - lag < GRID / 2) {
        this.correlation[lag] = 0;
        continue;
      }
      let sum = 0;
      for (let i = lag; i < n; i += 1) sum += this.line[i] * this.line[i - lag];
      this.correlation[lag] = sum / (n - lag) / this.zeroLag;
    }
    this.slice += 1;
    if (this.slice < SLICES) return;
    this.slice = 0;
    this.decide();
  }

  private snapshot(): void {
    const n = this.filled;
    let mean = 0;
    for (let i = 0; i < n; i += 1) {
      const value = this.ring[(this.write - n + i + WINDOW) % WINDOW];
      this.line[i] = value;
      mean += value;
    }
    mean /= n;
    let power = 0;
    for (let i = 0; i < n; i += 1) {
      this.line[i] -= mean;
      power += this.line[i] * this.line[i];
    }
    this.lineLength = n;
    this.zeroLag = Math.max(1e-9, power / n);
    this.sinceLine = 0;
  }

  /** The correlation around a fractional lag, highest of the neighbors. */
  private around(lag: number, reach = 1): number {
    let best = 0;
    for (let i = Math.max(MIN_LAG - 1, Math.floor(lag) - reach + 1); i <= Math.min(LAGS - 1, Math.floor(lag) + reach); i += 1)
      if (this.correlation[i] > best) best = this.correlation[i];
    return best;
  }

  private decide(): void {
    let best = 0;
    let lag = 0;
    for (let i = MIN_LAG; i <= MAX_LAG; i += 1) {
      const octaves = Math.log2((60 * GRID) / i / 120);
      const score = (this.around(i) + 0.8 * this.around(2 * i, 2) + 0.5 * this.around(3 * i, 2) + 0.4 * this.around(4 * i, 3)) * Math.exp(-0.5 * (octaves / 1.1) ** 2);
      if (score > best) {
        best = score;
        lag = i;
      }
    }
    if (!lag) return this.lose();
    // Clicks at 174 also repeat at 87: when the half period is as regular, it is the beat.
    if (lag / 2 >= MIN_LAG && this.around(lag / 2, 2) > 0.72 * this.around(lag, 2)) lag /= 2;
    const strength = this.around(lag, 2);
    if (strength < 0.08) return this.lose();
    const period = this.refine(lag);
    const bpm = (60 * GRID) / period;
    if (bpm < MIN_BPM - 1 || bpm > MAX_BPM + 1) return this.lose();

    const near = this.candidate > 0 && Math.abs(bpm / this.candidate - 1) < 0.04;
    this.agreed = near ? this.agreed + 1 : 1;
    this.candidate = near ? this.candidate + (bpm - this.candidate) * 0.5 : bpm;
    const target = Math.min(1, Math.max(0, (strength - 0.05) / 0.45)) * Math.min(1, this.agreed / 3);
    if (this.bpm === null || Math.abs(this.bpm / this.candidate - 1) < 0.04) {
      const fresh = this.bpm === null;
      this.bpm = fresh ? this.candidate : this.bpm! + (this.candidate - this.bpm!) * 0.4;
      this.confidence += (target - this.confidence) * 0.5;
      this.align(fresh || this.confidence < TEMPO_LOCK);
    } else if (this.agreed >= 3) {
      // Three readings in a row say something else: the song changed.
      this.bpm = this.candidate;
      this.confidence = Math.min(this.confidence, target);
      this.align(true);
    } else this.confidence *= 0.85;
  }

  private lose(): void {
    this.agreed = 0;
    this.confidence *= 0.7;
    if (this.confidence < 0.05) {
      this.bpm = null;
      this.confidence = 0;
    }
  }

  /** The period to a fraction of a cell: the peak near its fourth (third, second) multiple is that much sharper. */
  private refine(lag: number): number {
    let period = this.peak(lag, 2) ?? lag;
    for (let m = 2; m <= MULTIPLES; m += 1) {
      const at = this.peak(period * m, 2);
      if (at !== null) period = at / m;
    }
    return period;
  }

  private peak(lag: number, reach: number): number | null {
    let best = 0;
    let at = 0;
    const center = Math.round(lag);
    for (let i = Math.max(MIN_LAG, center - reach); i <= Math.min(LAGS - 2, center + reach); i += 1)
      if (this.correlation[i] > best) {
        best = this.correlation[i];
        at = i;
      }
    if (!at) return null;
    const a = this.correlation[at - 1];
    const c = this.correlation[at + 1];
    const curve = a - 2 * best + c;
    return curve < 0 ? at + Math.max(-0.5, Math.min(0.5, (0.5 * (a - c)) / curve)) : at;
  }

  /** Where the last beat was: the offset at which the curve's newest periods add up to the most. */
  private align(jump: boolean): void {
    if (this.bpm === null) return;
    const period = (60 * GRID) / this.bpm;
    const n = this.lineLength;
    const beats = Math.min(8, Math.floor((n - 2) / period));
    if (beats < 2) return;
    let best = -Infinity;
    let offset = 0;
    for (let o = 0; o < period; o += 1) {
      let sum = 0;
      for (let k = 0; k < beats; k += 1) {
        const at = n - 1 - o - k * period;
        const i = Math.floor(at);
        if (i < 1) break;
        sum += (this.line[i] + (this.line[i + 1 < n ? i + 1 : i] - this.line[i]) * (at - i)) * (1 - 0.07 * k);
      }
      if (sum > best) {
        best = sum;
        offset = o;
      }
    }
    // The curve ends `sinceLine` cells ago, and a rise is spread over the frame that saw it.
    const measured = ((offset + this.sinceLine + 0.5) / period) % 1;
    let error = measured - this.phase;
    error -= Math.round(error);
    if (jump) {
      this.phase = measured;
      this.strays = 0;
      return;
    }
    if (Math.abs(error) > 0.2) {
      this.strays += 1;
      if (this.strays >= 3) {
        this.phase = measured;
        this.strays = 0;
      }
      return;
    }
    this.strays = 0;
    this.phase += error * 0.3;
    if (this.phase < 0) this.phase = 0;
  }
}

function amplitude(db: number): number {
  return db > -120 ? Math.exp(db * 0.11512925464970229) : 0;
}
