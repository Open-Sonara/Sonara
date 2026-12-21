/**
 * What MilkDrop's equations hear: `bass`, `mid`, `treb` compare this moment with the last seconds of the same song
 * (1 = as usual, below 0.7 quiet, above 1.3 loud). That is another scale than Sonara's own 0–1 `bass`, so it is worked
 * out here from the spectrum and never mixed with it.
 */
import { findTrigger } from "../../analysis/features";
import { type AnalysisFrame, BANDS, MAX_HZ, MIN_HZ, spectrumToDb } from "../../analysis/frame";

/** Samples of a waveform and values of a spectrum, as presets know them. */
export const WAVE = 576;
export const BINS = 512;
/** What a bin of the spectrum stands for. */
const BIN_HZ = 22_050 / BINS;
/** Bass, middle and treble in Hz. */
const RANGES = [20, 320, 2800, 11_025];
/** Below this there is nothing to compare with: everything is "as usual". */
const SILENT = 1e-5;

const amplitude = (value: number): number => (value > 0 ? Math.exp(spectrumToDb(value) * 0.11512925464970229) : 0);

/** One band's memory: the short and the long average. Speeds are given for 30 frames per second. */
export class Level {
  now = 1;
  soft = 1;
  private short = 0;
  private long = 0;
  private steps = 0;

  step(sum: number, fps: number): void {
    const each = 30 / fps;
    // After silence, the long average starts as the plain mean of what came since: the first sound is "as usual".
    if (this.long < SILENT && sum >= SILENT) this.steps = 0;
    this.steps += 1;
    const quick = Math.pow(sum > this.short ? 0.2 : 0.5, each);
    this.short = this.steps === 1 ? sum : sum + (this.short - sum) * quick;
    this.long += (sum - this.long) * Math.max(1 / this.steps, 1 - Math.pow(0.992, each));
    if (this.long < SILENT) {
      this.now = this.soft = 1;
      return;
    }
    this.now = sum / this.long;
    this.soft = this.short / this.long;
  }
}

export class MilkSound {
  readonly levels = [new Level(), new Level(), new Level()] as const;
  readonly waveL = new Float32Array(WAVE);
  readonly waveR = new Float32Array(WAVE);
  /** Strength per bin, on the scale custom waves are written for. */
  readonly spectrumL = new Float32Array(BINS);
  readonly spectrumR = new Float32Array(BINS);
  private readonly sums = [0, 0, 0];
  private loudest = 0.2;
  private drift = 0;

  /** Takes over what the analysis says; once per drawn frame. */
  listen(frame: AnalysisFrame, dt: number, withSpectrum: boolean): void {
    this.measure(frame);
    if (frame.hasWaveform) this.waves(frame, dt);
    else this.drawn(frame, dt);
    if (!withSpectrum) return;
    this.bins(frame, frame.spectrumL, this.spectrumL);
    if (frame.spectrumR === frame.spectrumL) this.spectrumR.set(this.spectrumL);
    else this.bins(frame, frame.spectrumR, this.spectrumR);
  }

  /** One step of the picture. */
  step(fps: number): void {
    for (let i = 0; i < 3; i += 1) this.levels[i].step(this.sums[i], fps);
  }

  private measure(frame: AnalysisFrame): void {
    const { sums } = this;
    for (let r = 0; r < 3; r += 1) {
      let sum = 0;
      if (frame.hasSpectrum) {
        const hz = frame.sampleRate / (2 * frame.bins);
        const from = Math.max(1, Math.round(RANGES[r] / hz));
        const to = Math.min(frame.bins, Math.round(RANGES[r + 1] / hz));
        for (let i = from; i < to; i += 1) sum += amplitude(frame.spectrum[i]);
      } else {
        // A stored analysis or another device: 32 bands, evenly by octave.
        for (let i = 0; i < BANDS; i += 1) {
          const at = MIN_HZ * Math.pow(MAX_HZ / MIN_HZ, (i + 0.5) / BANDS);
          if (at >= RANGES[r] && at < RANGES[r + 1]) sum += amplitude(frame.bands[i]);
        }
      }
      sums[r] = sum;
    }
  }

  /** The newest samples, louder when the song is quiet: presets are written for full volume. */
  private waves(frame: AnalysisFrame, dt: number): void {
    const { waveformL, waveformR, waveform } = frame;
    const room = waveform.length - WAVE;
    const from = room > WAVE ? findTrigger(waveform, WAVE) : Math.max(0, room);
    let peak = 0;
    for (let i = 0; i < WAVE; i += 1) {
      const l = waveformL[from + i] ?? 0;
      const r = waveformR[from + i] ?? 0;
      this.waveL[i] = l;
      this.waveR[i] = r;
      const a = l < 0 ? -l : l;
      const b = r < 0 ? -r : r;
      if (a > peak) peak = a;
      if (b > peak) peak = b;
    }
    this.loudest = peak > this.loudest ? peak : this.loudest + (peak - this.loudest) * (1 - Math.exp(-dt / 8));
    const gain = Math.min(5, 0.8 / Math.max(0.05, this.loudest));
    for (let i = 0; i < WAVE; i += 1) {
      this.waveL[i] *= gain;
      this.waveR[i] *= gain;
    }
  }

  /**
   * No samples, only levels by frequency (a stored analysis): lines are drawn from those, slow waves for the low bands
   * and quick ones for the high bands, each as strong as its band. With nothing to hear they are flat.
   */
  private drawn(frame: AnalysisFrame, dt: number): void {
    const { waveL, waveR } = this;
    waveL.fill(0);
    waveR.fill(0);
    this.drift += dt;
    for (let b = 1; b < BANDS; b += 3) {
      const level = frame.bands[b];
      if (level <= 0.02) continue;
      const strong = (level * level * 0.7) / (1 + b * 0.05);
      const turns = 1.5 * Math.pow(1.22, b);
      const phase = this.drift * (1.1 + b * 0.37);
      for (let i = 0; i < WAVE; i += 1) {
        const angle = (i / WAVE) * Math.PI * 2 * turns + phase;
        waveL[i] += strong * Math.sin(angle);
        waveR[i] += strong * Math.sin(angle + 1.1 + b);
      }
    }
  }

  /** From decibels per fine bin to 512 values, the high ones lifted like MilkDrop's equalizer does it. */
  private bins(frame: AnalysisFrame, from: Float32Array, out: Float32Array): void {
    if (!frame.hasSpectrum) {
      for (let i = 0; i < BINS; i += 1) {
        const at = (Math.log(Math.max(MIN_HZ, (i + 0.5) * BIN_HZ) / MIN_HZ) / Math.log(MAX_HZ / MIN_HZ)) * BANDS;
        out[i] = at < BANDS ? amplitude(frame.bands[Math.floor(at)]) * lift(i) : 0;
      }
      return;
    }
    const hz = frame.sampleRate / (2 * frame.bins);
    for (let i = 0; i < BINS; i += 1) {
      const first = Math.floor((i * BIN_HZ) / hz);
      const last = Math.min(frame.bins - 1, Math.max(first, Math.floor(((i + 1) * BIN_HZ) / hz) - 1));
      let power = 0;
      for (let k = first; k <= last; k += 1) {
        const a = amplitude(from[k] ?? 0);
        power += a * a;
      }
      out[i] = Math.sqrt(power) * lift(i);
    }
  }
}

/**
 * From an analyser's amplitude to MilkDrop's: its transform doesn't divide by the length, works on ±128 and has no
 * window (a factor of about 175,000 together), and low bins count less.
 */
const lift = (i: number): number => -3500 * Math.log((BINS - i) / BINS);
