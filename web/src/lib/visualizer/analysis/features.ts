/**
 * From one window of sound to numbers a picture can use. Pure maths over arrays: no Web Audio, no clock of its own.
 * Everything that depends on the analysis size is prepared once (`FeatureExtractor.prepare`), so a frame allocates
 * nothing.
 */
import { BANDS, dbToSpectrum, MAX_HZ, MIN_HZ, SPECTRUM_MAX_DB, SPECTRUM_MIN_DB, type AnalysisFrame } from "./frame";
import { kWeights, LoudnessMeter } from "./loudness";

/** One window of sound as an AnalyserNode (or fft.ts) gives it. */
export interface Signal {
  sampleRate: number;
  fftSize: number;
  stereo: boolean;
  /** Decibels per bin (`fftSize / 2` values). Without stereo both are the same array. */
  dbL: Float32Array<ArrayBuffer>;
  dbR: Float32Array<ArrayBuffer>;
  /** The window's samples, oldest first (`fftSize` values). */
  timeL: Float32Array<ArrayBuffer>;
  timeR: Float32Array<ArrayBuffer>;
  /** A short window of its own for onsets (their moment matters more than their pitch); null = use dbL/dbR. */
  onsetDb: Float32Array<ArrayBuffer> | null;
}

export function createSignal(fftSize: number, stereo: boolean, sampleRate: number, onsetFftSize: number | null = null): Signal {
  const dbL = new Float32Array(fftSize / 2).fill(-Infinity);
  const timeL = new Float32Array(fftSize);
  return {
    sampleRate,
    fftSize,
    stereo,
    dbL,
    dbR: stereo ? new Float32Array(fftSize / 2).fill(-Infinity) : dbL,
    timeL,
    timeR: stereo ? new Float32Array(fftSize) : timeL,
    onsetDb: onsetFftSize ? new Float32Array(onsetFftSize / 2).fill(-Infinity) : null,
  };
}

/** Mean of the squared Blackman window (α = 0.16) that AnalyserNode uses: turns bin power back into signal power. */
export const WINDOW_POWER = 0.3046;
const LN10_10 = Math.LN10 / 10;

const clamp01 = (x: number) => (x > 0 ? (x < 1 ? x : 1) : 0);

/** One-pole smoothing: the part of the way to go in `dt` seconds with time constant `tau`. */
export function glide(dt: number, tau: number): number {
  return tau <= 0 ? 1 : 1 - Math.exp(-dt / tau);
}

/** An amplitude (0–1 linear) on a 60 dB scale, 0–1. */
export function amplitudeToLevel(amplitude: number): number {
  return amplitude <= 0.001 ? 0 : clamp01((20 * Math.log10(amplitude) + 60) / 60);
}

// ---------------------------------------------------------------------------------------------------------------------
// Bars

export interface BandMap {
  count: number;
  bins: number;
  sampleRate: number;
  /** Fractional bin edges, `count + 1` values. */
  edges: Float32Array;
  /** Added to each value (weighting per octave, in 0–1 units). */
  tilt: Float32Array;
  /** Center frequency of each bar, Hz. */
  centers: Float32Array;
}

export interface BandMapOptions {
  from?: number;
  to?: number;
  /** Evenly by octave (as we hear pitch), by the ear's critical bands (the middle gets more room), or by Hz. */
  scale?: "log" | "bark" | "linear";
  /** dB per octave around 1 kHz. Music falls by about 3 dB per octave, so 3 makes bars even. */
  tilt?: number;
}

/** Critical bands of the ear (Traunmüller's formula), and back. */
const bark = (hz: number) => (26.81 * hz) / (1960 + hz) - 0.53;
const fromBark = (z: number) => (1960 * (z + 0.53)) / (26.28 - z);

/** Where `count` bars between two frequencies lie in a spectrum. Build once, apply every frame. */
export function createBandMap(count: number, bins: number, sampleRate: number, options: BandMapOptions = {}): BandMap {
  const nyquist = sampleRate / 2;
  const from = Math.max(1, Math.min(options.from ?? MIN_HZ, nyquist / 2));
  const to = Math.max(from * 1.01, Math.min(options.to ?? MAX_HZ, nyquist));
  const perOctave = (options.tilt ?? 3) / (SPECTRUM_MAX_DB - SPECTRUM_MIN_DB);
  const edges = new Float32Array(count + 1);
  const tilt = new Float32Array(count);
  const centers = new Float32Array(count);
  const lowest = bark(from);
  const highest = bark(to);
  const hz = (i: number) => {
    if (options.scale === "linear") return from + ((to - from) * i) / count;
    if (options.scale === "bark") return fromBark(lowest + ((highest - lowest) * i) / count);
    return from * Math.pow(to / from, i / count);
  };
  for (let i = 0; i <= count; i += 1) edges[i] = Math.min(bins, (hz(i) / nyquist) * bins);
  for (let i = 0; i < count; i += 1) {
    centers[i] = options.scale === "linear" ? (hz(i) + hz(i + 1)) / 2 : Math.sqrt(Math.max(1, hz(i)) * hz(i + 1));
    tilt[i] = perOctave * Math.log2(centers[i] / 1000);
  }
  return { count, bins, sampleRate, edges, tilt, centers };
}

/**
 * Fills `out` with one value (0–1) per bar: the loudest bin of a wide bar, interpolated between bins for a bar that is
 * narrower than one (so low bars don't come in steps). `lift` is `frame.lift` or 0.
 */
export function applyBandMap(map: BandMap, spectrum: Float32Array, out: Float32Array, lift = 0): void {
  const last = spectrum.length - 1;
  for (let i = 0; i < map.count; i += 1) {
    const lo = map.edges[i];
    const hi = map.edges[i + 1];
    let value: number;
    if (hi - lo < 1.5) {
      const at = Math.max(0, Math.min(last, (lo + hi) / 2 - 0.5));
      const j = Math.floor(at);
      const a = spectrum[j];
      value = a + (spectrum[Math.min(last, j + 1)] - a) * (at - j);
    } else {
      value = 0;
      const end = Math.min(last, Math.ceil(hi) - 1);
      for (let j = Math.floor(lo); j <= end; j += 1) if (spectrum[j] > value) value = spectrum[j];
    }
    // Next to nothing stays next to nothing: the last 8 dB above the floor are lifted less and less.
    out[i] = value > 0 ? clamp01(value + (map.tilt[i] + lift) * (value < 0.1 ? value * 10 : 1)) : 0;
  }
}

/** The level of a frequency range in a frame, 0–1, with the song's lift: what a "band" mapping or node reads. */
export function bandLevel(frame: AnalysisFrame, from: number, to: number): number {
  if (!frame.hasSpectrum || frame.bins === 0) return bandLevelFromBands(frame, from, to);
  const perBin = frame.sampleRate / 2 / frame.bins;
  const lo = Math.max(0, from / perBin - 0.5);
  const hi = Math.min(frame.bins - 1, Math.max(lo, to / perBin - 0.5));
  let value = 0;
  if (hi - lo < 1) {
    const at = (lo + hi) / 2;
    const j = Math.floor(at);
    const a = frame.spectrum[j];
    value = a + (frame.spectrum[Math.min(frame.bins - 1, j + 1)] - a) * (at - j);
  } else {
    // The mean of the louder part: a mean alone sinks in wide bands, a maximum alone jumps.
    let sum = 0;
    let peak = 0;
    const start = Math.ceil(lo);
    const end = Math.floor(hi);
    for (let j = start; j <= end; j += 1) {
      const v = frame.spectrum[j];
      sum += v;
      if (v > peak) peak = v;
    }
    value = (peak + sum / Math.max(1, end - start + 1)) / 2;
  }
  if (value <= 0) return 0;
  const center = Math.sqrt(Math.max(1, from) * Math.max(1, to));
  return clamp01(value + (3 / (SPECTRUM_MAX_DB - SPECTRUM_MIN_DB)) * Math.log2(center / 1000) + frame.lift);
}

function bandLevelFromBands(frame: AnalysisFrame, from: number, to: number): number {
  const octaves = Math.log(MAX_HZ / MIN_HZ);
  const lo = Math.max(0, Math.min(BANDS - 1, Math.floor((Math.log(Math.max(MIN_HZ, from) / MIN_HZ) / octaves) * BANDS)));
  const hi = Math.max(lo, Math.min(BANDS - 1, Math.floor((Math.log(Math.max(MIN_HZ, to) / MIN_HZ) / octaves) * BANDS)));
  let sum = 0;
  for (let i = lo; i <= hi; i += 1) sum += frame.bands[i];
  const value = sum / (hi - lo + 1);
  return value <= 0 ? 0 : clamp01(value + frame.lift);
}

// ---------------------------------------------------------------------------------------------------------------------
// Adaptive gain

/**
 * Scales a level to this song: 1 is about its loudest recent moment, a steady tone settles near 0.7. The reference
 * rises quickly, falls slowly, and never goes below `floor`, so noise in a pause isn't blown up.
 */
export class AdaptiveGain {
  private peak: number;
  private mean: number;
  private settling = 0;
  constructor(
    private readonly start: number,
    private readonly floor: number,
    private readonly shape = 0.7,
  ) {
    this.peak = start;
    this.mean = start / 2;
  }

  reset(): void {
    this.peak = this.start;
    this.mean = this.start / 2;
    this.settling = 3;
  }

  /** After a track change without a cut: find the new song's level sooner, without a jump. */
  soften(seconds = 4): void {
    this.settling = Math.max(this.settling, seconds);
  }

  next(value: number, dt: number): number {
    if (this.settling > 0) this.settling -= dt;
    const fall = this.settling > 0 ? 1.5 : 7;
    this.peak += (value - this.peak) * glide(dt, value > this.peak ? 0.04 : fall);
    this.mean += (value - this.mean) * glide(dt, 3);
    const reference = Math.max(this.floor, this.peak, this.mean * 1.6);
    return value <= 0 ? 0 : Math.min(1, Math.pow(value / reference, this.shape));
  }
}

/** The gains of the three ranges and of the whole, as every source uses them. */
export const createGains = () => ({ bass: new AdaptiveGain(0.12, 0.01), mid: new AdaptiveGain(0.09, 0.008), treble: new AdaptiveGain(0.025, 0.002), level: new AdaptiveGain(0.18, 0.012) });

/** Where bass, mid and treble meet, Hz. */
export const RANGES = { from: MIN_HZ, bass: 180, mid: 3500, to: MAX_HZ } as const;

/** What to add to bands so that the song's loudest reach 0.92: from the loudest band lately. Never more than 24 dB. */
export const liftFor = (top: number) => Math.max(-0.2, Math.min(0.3, 0.92 - top));

// ---------------------------------------------------------------------------------------------------------------------
// The extractor

const DYNAMICS_BUCKETS = 30;
const BUCKET_S = 0.1;

export class FeatureExtractor {
  /** Mono power per bin of the newest window. */
  power: Float32Array = new Float32Array(0);
  private cumulative = new Float64Array(1);
  private weights: Float32Array = new Float32Array(0);
  private bandEdges: Float32Array = new Float32Array(BANDS + 1);
  private bandTilt: Float32Array = new Float32Array(BANDS);
  private octaveOf: Float32Array = new Float32Array(0);
  private bins = 0;
  private sampleRate = 0;
  private readonly gains = createGains();
  /** Multiplies how long bands and the centroid take to fall. */
  smoothing = 1;
  private readonly loudness = new LoudnessMeter();
  private top = 0.78;
  private settling = 0;
  private readonly bucketPeak = new Float32Array(DYNAMICS_BUCKETS);
  private readonly bucketPower = new Float32Array(DYNAMICS_BUCKETS);
  private readonly bucketTime = new Float32Array(DYNAMICS_BUCKETS);
  private bucket = 0;

  /** Builds the tables for an analysis size. Called when needs change, not per frame. */
  prepare(bins: number, sampleRate: number): void {
    if (bins === this.bins && sampleRate === this.sampleRate) return;
    this.bins = bins;
    this.sampleRate = sampleRate;
    this.power = new Float32Array(bins);
    this.cumulative = new Float64Array(bins + 1);
    this.weights = kWeights(bins, sampleRate);
    const map = createBandMap(BANDS, bins, sampleRate);
    this.bandEdges = map.edges;
    this.bandTilt = map.tilt;
    this.octaveOf = new Float32Array(bins);
    const perBin = sampleRate / 2 / bins;
    const span = Math.log(MAX_HZ / MIN_HZ);
    for (let i = 0; i < bins; i += 1) this.octaveOf[i] = clamp01(Math.log(Math.max(1, i * perBin) / MIN_HZ) / span);
  }

  reset(): void {
    for (const gain of Object.values(this.gains)) gain.reset();
    this.loudness.reset();
    this.top = 0.78;
    this.settling = 3;
    this.bucketPeak.fill(0);
    this.bucketPower.fill(0);
    this.bucketTime.fill(0);
  }

  soften(): void {
    for (const gain of Object.values(this.gains)) gain.soften();
    this.settling = Math.max(this.settling, 4);
  }

  /** Power between two frequencies, from the running sum (parts of bins count in part). */
  private between(from: number, to: number): number {
    const perBin = this.sampleRate / 2 / this.bins;
    return this.sumTo(to / perBin + 0.5) - this.sumTo(from / perBin + 0.5);
  }

  private sumTo(bin: number): number {
    const at = Math.max(0, Math.min(this.bins, bin));
    const i = Math.floor(at);
    const a = this.cumulative[i];
    return i >= this.bins ? a : a + (this.cumulative[i + 1] - a) * (at - i);
  }

  /** Fills levels, spectrum, bands and waveform of `frame` from `signal`. `dt` = seconds since the last analysis. */
  process(signal: Signal, frame: AnalysisFrame, dt: number): void {
    const bins = signal.fftSize / 2;
    this.prepare(bins, signal.sampleRate);
    this.spectrum(signal, frame, bins);
    this.samples(signal, frame, dt);

    const amplitude = (power: number) => Math.sqrt((2 * Math.max(0, power)) / WINDOW_POWER);
    const bass = amplitude(this.between(RANGES.from, RANGES.bass));
    const mid = amplitude(this.between(RANGES.bass, RANGES.mid));
    const treble = amplitude(this.between(RANGES.mid, RANGES.to));
    frame.bassRaw = amplitudeToLevel(bass);
    frame.midRaw = amplitudeToLevel(mid);
    frame.trebleRaw = amplitudeToLevel(treble);
    frame.bass = this.gains.bass.next(bass, dt);
    frame.mid = this.gains.mid.next(mid, dt);
    frame.treble = this.gains.treble.next(treble, dt);
    frame.energy = this.gains.level.next(frame.rms, dt);

    this.displayBands(frame, dt);
    this.centroid(frame, dt);

    let weighted = 0;
    for (let i = 1; i < bins; i += 1) weighted += this.power[i] * this.weights[i];
    // Both channels count (ITU-R BS.1770); the mono power is their mean.
    frame.loudness = this.loudness.push((4 * weighted) / WINDOW_POWER, dt);
    frame.sampleRate = signal.sampleRate;
    frame.hasSpectrum = true;
    frame.hasWaveform = true;
    frame.hasStereo = signal.stereo;
  }

  private spectrum(signal: Signal, frame: AnalysisFrame, bins: number): void {
    const { dbL, dbR, stereo } = signal;
    const { power, cumulative } = this;
    let sum = 0;
    cumulative[0] = 0;
    for (let i = 0; i < bins; i += 1) {
      const l = dbL[i];
      let p = l > -200 ? Math.exp(l * LN10_10) : 0;
      if (stereo) {
        const r = dbR[i];
        p = (p + (r > -200 ? Math.exp(r * LN10_10) : 0)) / 2;
        frame.spectrumL[i] = dbToSpectrum(l);
        frame.spectrumR[i] = dbToSpectrum(r);
        frame.spectrum[i] = p > 0 ? dbToSpectrum(Math.log(p) / LN10_10) : 0;
      } else frame.spectrum[i] = dbToSpectrum(l);
      power[i] = p;
      sum += p;
      cumulative[i + 1] = sum;
    }
  }

  private samples(signal: Signal, frame: AnalysisFrame, dt: number): void {
    const { timeL, timeR, stereo, fftSize } = signal;
    const count = frame.waveform.length;
    const offset = fftSize - count;
    // Levels from the newest part only: a long window would smear them.
    const window = Math.min(fftSize, 2048);
    const from = fftSize - window;
    let ll = 0;
    let rr = 0;
    let lr = 0;
    let peak = 0;
    for (let i = from; i < fftSize; i += 1) {
      const l = timeL[i];
      const r = timeR[i];
      ll += l * l;
      rr += r * r;
      lr += l * r;
      const a = l < 0 ? -l : l;
      const b = r < 0 ? -r : r;
      if (a > peak) peak = a;
      if (b > peak) peak = b;
    }
    if (stereo) {
      for (let i = 0; i < count; i += 1) {
        const l = timeL[offset + i];
        const r = timeR[offset + i];
        frame.waveformL[i] = l;
        frame.waveformR[i] = r;
        frame.waveform[i] = (l + r) / 2;
      }
    } else for (let i = 0; i < count; i += 1) frame.waveform[i] = timeL[offset + i];

    const power = (ll + rr) / (2 * window);
    frame.rms = Math.sqrt(power);
    frame.peak = Math.min(1, peak);
    const ease = glide(dt, 0.12);
    const total = ll + rr;
    if (total > 1e-7 * window) {
      const l = Math.sqrt(ll);
      const r = Math.sqrt(rr);
      frame.balance += ((r - l) / (l + r) - frame.balance) * ease;
      // Side against mid energy: 0 for mono, 1 when both sides have nothing in common.
      const side = Math.max(0, total - 2 * lr);
      const middle = Math.max(1e-9, total + 2 * lr);
      const wide = Math.min(1, (2 * side) / (side + middle));
      frame.width += (wide - frame.width) * ease;
    } else {
      frame.balance -= frame.balance * ease;
      frame.width -= frame.width * ease;
    }
    this.dynamics(frame, peak, power, dt);
  }

  private dynamics(frame: AnalysisFrame, peak: number, power: number, dt: number): void {
    if (this.bucketTime[this.bucket] >= BUCKET_S) {
      this.bucket = (this.bucket + 1) % DYNAMICS_BUCKETS;
      this.bucketPeak[this.bucket] = 0;
      this.bucketPower[this.bucket] = 0;
      this.bucketTime[this.bucket] = 0;
    }
    if (peak > this.bucketPeak[this.bucket]) this.bucketPeak[this.bucket] = peak;
    this.bucketPower[this.bucket] += power * dt;
    this.bucketTime[this.bucket] += dt;
    let top = 0;
    let sum = 0;
    let time = 0;
    for (let i = 0; i < DYNAMICS_BUCKETS; i += 1) {
      if (this.bucketPeak[i] > top) top = this.bucketPeak[i];
      sum += this.bucketPower[i];
      time += this.bucketTime[i];
    }
    const mean = time > 0 ? Math.sqrt(sum / time) : 0;
    frame.dynamics = top > 1e-4 && mean > 1e-5 ? Math.min(40, 20 * Math.log10(top / mean)) : 0;
  }

  private displayBands(frame: AnalysisFrame, dt: number): void {
    const rise = glide(dt, 0.015);
    const fall = glide(dt, 0.12 * this.smoothing);
    let top = 0;
    for (let i = 0; i < BANDS; i += 1) {
      const lo = this.bandEdges[i];
      const hi = Math.max(this.bandEdges[i + 1], lo + 1);
      const mean = (this.sumTo(hi) - this.sumTo(lo)) / (hi - lo);
      const value = mean > 0 ? dbToSpectrum(Math.log(mean) / LN10_10) : 0;
      const target = value > 0 ? clamp01(value + this.bandTilt[i]) : 0;
      const current = frame.bands[i];
      frame.bands[i] = current + (target - current) * (target > current ? rise : fall);
      if (target > top) top = target;
    }
    if (this.settling > 0) this.settling -= dt;
    if (top > 0.12) this.top += (top - this.top) * glide(dt, top > this.top ? 0.25 : this.settling > 0 ? 2 : 9);
    frame.lift = liftFor(this.top);
  }

  private centroid(frame: AnalysisFrame, dt: number): void {
    let sum = 0;
    let weight = 0;
    for (let i = 1; i < this.bins; i += 1) {
      const p = this.power[i];
      if (p < 1e-10) continue;
      const a = Math.sqrt(p);
      sum += a * this.octaveOf[i];
      weight += a;
    }
    const target = weight > 1e-5 ? sum / weight : 0;
    frame.centroid += (target - frame.centroid) * glide(dt, 0.08 * this.smoothing);
  }
}

/**
 * Where to start drawing a waveform so that it stands still instead of running through the picture: just before it
 * rises through zero, taking the steepest rise in the part that can be skipped. `length` samples follow the result.
 */
export function findTrigger(wave: Float32Array, length: number): number {
  const latest = wave.length - length - 1;
  let best = Math.max(0, latest);
  let rise = 0;
  for (let i = latest; i > 0; i -= 1) {
    if (wave[i - 1] >= 0 || wave[i] < 0) continue;
    // Over a few samples: noise crosses zero everywhere, the main wave does it slowly but far.
    const height = wave[Math.min(wave.length - 1, i + 12)] - wave[Math.max(0, i - 12)];
    if (height > rise * 1.05) {
      rise = height;
      best = i;
    }
  }
  return best;
}
