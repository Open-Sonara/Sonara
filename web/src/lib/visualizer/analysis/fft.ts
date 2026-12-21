/**
 * A small radix-2 FFT with AnalyserNode's window and scale, for signals that don't come from Web Audio: the sample
 * signal of previews, sounds decoded in the lab, tests.
 */
export class Fft {
  private readonly re: Float64Array;
  private readonly im: Float64Array;
  private readonly cos: Float64Array;
  private readonly sin: Float64Array;
  private readonly window: Float64Array;
  private readonly order: Uint32Array;

  constructor(readonly size: number) {
    this.re = new Float64Array(size);
    this.im = new Float64Array(size);
    this.cos = new Float64Array(size / 2);
    this.sin = new Float64Array(size / 2);
    this.window = new Float64Array(size);
    this.order = new Uint32Array(size);
    const bits = Math.log2(size);
    for (let i = 0; i < size / 2; i += 1) {
      this.cos[i] = Math.cos((2 * Math.PI * i) / size);
      this.sin[i] = -Math.sin((2 * Math.PI * i) / size);
    }
    for (let i = 0; i < size; i += 1) {
      const x = i / size;
      this.window[i] = 0.42 - 0.5 * Math.cos(2 * Math.PI * x) + 0.08 * Math.cos(4 * Math.PI * x);
      let r = 0;
      for (let b = 0; b < bits; b += 1) if (i & (1 << b)) r |= 1 << (bits - 1 - b);
      this.order[i] = r;
    }
  }

  /** Decibels per bin of the newest `size` samples of `time` (which may be longer). */
  decibels(time: Float32Array, out: Float32Array): void {
    const { size, re, im, cos, sin } = this;
    const offset = time.length - size;
    for (let i = 0; i < size; i += 1) {
      const j = this.order[i];
      re[i] = time[offset + j] * this.window[j];
      im[i] = 0;
    }
    for (let half = 1; half < size; half *= 2) {
      const step = size / (half * 2);
      for (let start = 0; start < size; start += half * 2) {
        for (let k = 0; k < half; k += 1) {
          const c = cos[k * step];
          const s = sin[k * step];
          const a = start + k;
          const b = a + half;
          const xr = re[b] * c - im[b] * s;
          const xi = re[b] * s + im[b] * c;
          re[b] = re[a] - xr;
          im[b] = im[a] - xi;
          re[a] += xr;
          im[a] += xi;
        }
      }
    }
    for (let i = 0; i < size / 2; i += 1) {
      const power = (re[i] * re[i] + im[i] * im[i]) / (size * size);
      out[i] = power > 0 ? 10 * Math.log10(power) : -Infinity;
    }
  }
}
