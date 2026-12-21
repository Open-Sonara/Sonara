/**
 * Onsets and tempo while the music plays: estimates, and called that everywhere they're shown.
 *
 * Onsets: the rise of the log spectrum (spectral flux) against its own recent past, after Böck, Krebs and Schedl
 * (ISMIR 2012). Rises are counted from an envelope that falls slowly, or two strings that beat against each other would
 * sound like drums. Tempo: the autocorrelation of 8 seconds of flux, 60–200 BPM, gives candidates; the one whose grid
 * meets the most onsets, and leaves the fewest between, wins (that settles half, double and three against two). The
 * beat's phase comes from the same curve and is corrected in small steps, so beats don't jump.
 *
 * Music without a beat must not get one: confidence needs onsets that stand out, not only a curve that repeats.
 * `testing.ts` has made-up pieces with known answers; tempo.test.ts holds this file to them.
 * The work is spread over frames; nothing is allocated after construction.
 */
import { createBandMap } from "./features";

export const MIN_BPM = 60;
export const MAX_BPM = 200;

/** Below this confidence there's no tempo to follow. */
export const TEMPO_LOCK = 0.35;

const FLUX_BANDS = 24;
const NARROWEST_HZ = 45;
/** Values per second of the onset curve. */
const GRID = 100;
const WINDOW = 8 * GRID;
const MIN_LAG = Math.floor((60 / MAX_BPM) * GRID);
const MAX_LAG = Math.ceil((60 / MIN_BPM) * GRID);
const MULTIPLES = 4;
const LAGS = MAX_LAG * MULTIPLES + 2;
/** Seconds one autocorrelation is spread over. */
const PASS_S = 0.4;
const HISTORY = 32;
/** The envelope a rise is counted from falls this much per second (decades of amplitude). */
const ENVELOPE_FALL = 5;
/** Flux of a clear drum or note is 6 and more; pads, rain and wind stay below 3. */
const CLEAR = 6;
const FAINT = 2;
const CANDIDATES = 5;
/** Beside the best candidate: half and double time, and three against two. */
const RELATIVES = [0.5, 2, 2 / 3, 1.5] as const;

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

  private readonly envelope = new Float32Array(FLUX_BANDS);
  /** The loudest band lately: flux must not depend on how loud a song is. */
  private level = 0;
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
  /** `line` with every peak a little wider: a grid may miss it by two cells. */
  private readonly wide = new Float32Array(WINDOW);
  private readonly correlation = new Float32Array(LAGS);
  private write = 0;
  private filled = 0;
  private cell = 0;
  private cellSum = 0;
  /** The next lag of the pass that runs; 0 = take a new snapshot first. */
  private nextLag = 0;
  private zeroLag = 0;
  private top = 0;
  /** What `grid` found last: how well a period fits (0–1), and how long ago its last beat was (cells). */
  private fit = 0;
  private offset = 0;
  private readonly lags = new Float32Array(CANDIDATES);
  private readonly scores = new Float32Array(CANDIDATES);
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
    this.envelope.fill(0);
    this.level = 0;
    this.recent.fill(0);
    this.ring.fill(0);
    this.write = this.filled = this.nextLag = 0;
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
    // At least as wide as a bin of a short window, whatever the size: the bass must not count many times, and the same
    // sound has to give the same flux.
    const least = Math.max(1, Math.round((NARROWEST_HZ * 2 * bins) / sampleRate));
    edges[0] = Math.max(1, Math.round(edges[0]));
    for (let i = 1; i <= FLUX_BANDS; i += 1) edges[i] = Math.max(edges[i - 1] + least, Math.round(edges[i]));
    this.edges = edges;
    this.envelope.fill(0);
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
    let loudest = 0;
    const gain = 100 / Math.max(0.002, this.level);
    const fall = ENVELOPE_FALL * hop;
    const stereo = dbL !== dbR;
    for (let b = 0; b < FLUX_BANDS; b += 1) {
      const from = this.edges[b];
      const to = Math.min(dbL.length, this.edges[b + 1]);
      let sum = 0;
      for (let i = from; i < to; i += 1) {
        sum += amplitude(dbL[i]);
        if (stereo) sum += amplitude(dbR[i]);
      }
      const mean = sum / (Math.max(1, to - from) * (stereo ? 2 : 1));
      if (mean > loudest) loudest = mean;
      const value = Math.log10(1 + gain * mean);
      const rise = value - this.envelope[b];
      this.envelope[b] = Math.max(value, this.envelope[b] - fall);
      if (rise > 0) {
        if (b < 6) low += rise;
        else rest += rise;
      }
    }
    this.level = Math.max(loudest, this.level * Math.exp(-hop / 6));
    if (this.warmup > 0) {
      // The first windows after a start or seek rise from nothing: that isn't an onset.
      this.warmup -= hop;
      this.feed(0, hop);
      return;
    }
    // The drums that carry the beat are mostly low; hats alone shouldn't double the tempo.
    const value = low * 1.6 + rest * 0.55;
    this.reference = Math.max(value, this.reference * Math.exp(-hop / 6));
    this.lowReference = Math.max(low, this.lowReference * Math.exp(-hop / 6));
    this.flux = Math.min(1, value / Math.max(this.reference, CLEAR));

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
    this.onset = value >= highest && value > Math.max(FAINT, mean * 1.35 + this.reference * 0.12) && this.sinceOnset > 0.07;
    if (this.onset) this.sinceOnset = 0;
    this.recent[this.recentAt] = value;
    this.recentAge[this.recentAt] = 0;
    this.recentAt = (this.recentAt + 1) % HISTORY;

    this.feed(value, hop);
    // Without a tempo, a strong bass onset is the best guess at a beat.
    if (this.onset && this.confidence < TEMPO_LOCK && low > Math.max(FAINT, this.lowReference * 0.45) && this.sinceBeat > 0.28) this.strike();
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
    if (this.filled >= 2.5 * GRID) this.correlate(hop);
  }

  private correlate(hop: number): void {
    if (this.nextLag === 0) this.snapshot();
    const total = LAGS - (MIN_LAG - 1);
    const to = Math.min(LAGS, this.nextLag + Math.ceil((total * hop) / PASS_S));
    const n = this.lineLength;
    for (let lag = this.nextLag; lag < to; lag += 1) {
      if (n - lag < GRID / 2) {
        this.correlation[lag] = 0;
        continue;
      }
      let sum = 0;
      for (let i = lag; i < n; i += 1) sum += this.line[i] * this.line[i - lag];
      this.correlation[lag] = sum / (n - lag) / this.zeroLag;
    }
    this.nextLag = to;
    if (to < LAGS) return;
    this.nextLag = 0;
    this.decide();
  }

  private snapshot(): void {
    const n = this.filled;
    const { line, wide } = this;
    let mean = 0;
    for (let i = 0; i < n; i += 1) {
      const value = this.ring[(this.write - n + i + WINDOW) % WINDOW];
      line[i] = value;
      mean += value;
    }
    mean /= n;
    let power = 0;
    let top = 0;
    for (let i = 0; i < n; i += 1) {
      line[i] -= mean;
      power += line[i] * line[i];
      if (line[i] > top) top = line[i];
    }
    for (let i = 0; i < n; i += 1) {
      let peak = 0;
      for (let k = Math.max(0, i - 2); k <= Math.min(n - 1, i + 2); k += 1) if (line[k] > peak) peak = line[k];
      wide[i] = peak;
    }
    this.lineLength = n;
    this.zeroLag = Math.max(1e-9, power / n);
    this.top = top;
    this.sinceLine = 0;
    this.nextLag = MIN_LAG - 1;
  }

  /**
   * Lays beats `period` cells apart over the curve, wherever they fit best. `fit` weighs how many of them meet an onset
   * against how much of the onsets they explain: twice too fast misses half of the first, twice too slow of the second.
   */
  private grid(period: number): void {
    const { wide, line, lineLength: n } = this;
    const clear = this.top * 0.45;
    let best = 0;
    this.fit = this.offset = 0;
    if (clear <= 0) return;
    for (let o = 0; o < period; o += 1) {
      let met = 0;
      let sum = 0;
      let weight = 0;
      for (let k = 0; ; k += 1) {
        const at = Math.round(n - 1 - o - k * period);
        if (at < 0) break;
        // Newer beats count more: the tempo may have moved.
        const w = 1 - (0.5 * k * period) / n;
        met += w * Math.min(1, wide[at] / clear);
        sum += wide[at];
        weight += w;
      }
      const score = weight > 0 ? (met / weight) * sum : 0;
      if (score > best) {
        best = score;
        this.offset = o;
        this.fit = met / weight;
      }
    }
    let all = 0;
    let near = 0;
    for (let i = 0; i < n; i += 1) {
      const value = line[i] - clear * 0.25;
      if (value <= 0) continue;
      all += value;
      const beats = (n - 1 - this.offset - i) / period;
      if (Math.abs(beats - Math.round(beats)) * period <= 3.5) near += value;
    }
    this.fit = all > 0 ? Math.sqrt(this.fit * (near / all)) : 0;
  }

  /** The correlation around a fractional lag, highest of the neighbors. */
  private around(lag: number, reach = 1): number {
    let best = 0;
    for (let i = Math.max(MIN_LAG - 1, Math.floor(lag) - reach + 1); i <= Math.min(LAGS - 1, Math.floor(lag) + reach); i += 1)
      if (this.correlation[i] > best) best = this.correlation[i];
    return best;
  }

  /** Keeps a candidate when it is among the best ones, highest first. */
  private consider(lag: number, score: number): void {
    const { lags, scores } = this;
    for (let i = 0; i < CANDIDATES; i += 1) {
      if (score <= scores[i]) continue;
      for (let k = CANDIDATES - 1; k > i; k -= 1) {
        lags[k] = lags[k - 1];
        scores[k] = scores[k - 1];
      }
      lags[i] = lag;
      scores[i] = score;
      return;
    }
  }

  private decide(): void {
    const { lags, scores } = this;
    lags.fill(0);
    scores.fill(0);
    let before = 0;
    let score = this.comb(MIN_LAG);
    for (let i = MIN_LAG; i <= MAX_LAG; i += 1) {
      const after = i < MAX_LAG ? this.comb(i + 1) : 0;
      if (score >= before && score >= after && score > 0) this.consider(i, score);
      before = score;
      score = after;
    }
    if (!lags[0]) return this.lose();

    let best = 0;
    let period = 0;
    let fit = 0;
    let offset = 0;
    for (let c = 0; c < CANDIDATES + RELATIVES.length; c += 1) {
      const lag = c < CANDIDATES ? lags[c] : lags[0] * RELATIVES[c - CANDIDATES];
      if (lag < MIN_LAG || lag > MAX_LAG) continue;
      const exact = this.refine(lag);
      this.grid(exact);
      // What was found before may stay unless something else is clearly better: no jumping between half and double.
      const known = this.bpm !== null && Math.abs(((60 * GRID) / exact / this.bpm) - 1) < 0.04 ? 1.12 : 1;
      // Eighths between syncopated drums fit a double tempo well, but one of them seldom sounds like the next.
      const alike = 0.4 + 0.6 * ramp(this.around(exact, 2), 0, 0.35);
      const worth = this.fit * Math.sqrt(this.comb(exact)) * alike * known;
      if (worth <= best) continue;
      best = worth;
      period = exact;
      ({ fit, offset } = this);
    }
    if (!period) return this.lose();
    const strength = this.around(period, 2);
    const bpm = (60 * GRID) / period;
    if (strength < 0.08 || bpm < MIN_BPM - 1 || bpm > MAX_BPM + 1) return this.lose();

    const near = this.candidate > 0 && Math.abs(bpm / this.candidate - 1) < 0.04;
    this.agreed = near ? this.agreed + 1 : 1;
    this.candidate = near ? this.candidate + (bpm - this.candidate) * 0.5 : bpm;
    const target = ramp(strength, 0.05, 0.45) * ramp(fit, 0.32, 0.54) * ramp(this.reference, FAINT * 1.3, CLEAR * 0.9) * Math.min(1, this.agreed / 3);
    if (this.bpm === null || Math.abs(this.bpm / this.candidate - 1) < 0.04) {
      const fresh = this.bpm === null;
      this.bpm = fresh ? this.candidate : this.bpm! + (this.candidate - this.bpm!) * 0.4;
      this.confidence += (target - this.confidence) * 0.5;
      this.align(offset, fresh || this.confidence < TEMPO_LOCK);
    } else if (this.agreed >= 3) {
      // Three readings in a row say something else: the song changed.
      this.bpm = this.candidate;
      this.confidence = Math.min(this.confidence, target);
      this.align(offset, true);
    } else this.confidence *= 0.85;
  }

  /** How much the curve repeats after a lag and its multiples. */
  private comb(lag: number): number {
    const octaves = Math.log2((60 * GRID) / lag / 120);
    return (this.around(lag) + 0.8 * this.around(2 * lag, 2) + 0.5 * this.around(3 * lag, 2) + 0.4 * this.around(4 * lag, 3)) * Math.exp(-0.5 * (octaves / 1.2) ** 2);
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

  /** Moves the phase to where the grid was found: `offset` cells before the end of the curve was a beat. */
  private align(offset: number, jump: boolean): void {
    if (this.bpm === null) return;
    const period = (60 * GRID) / this.bpm;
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

/** 0 at `from` and below, 1 at `to` and above. */
function ramp(x: number, from: number, to: number): number {
  const t = (x - from) / (to - from);
  return t > 0 ? (t < 1 ? t : 1) : 0;
}

function amplitude(db: number): number {
  return db > -120 ? Math.exp(db * 0.11512925464970229) : 0;
}
