/**
 * A random sequence from a seed (mulberry32): the same preset gives the same picture every time, in captures and in
 * tests. Layers get their seed as `env.seed` and never call `Math.random`.
 */
export class Random {
  /** In an array: a whole number above 2³⁰ in a plain field would be a new object at every step. */
  private readonly state = new Int32Array(1);

  /** `seed` 0–1 (`env.seed`) or any whole number. */
  constructor(seed: number) {
    this.state[0] = Math.floor((seed % 1) * 4294967296) ^ Math.floor(seed) ^ 0x9e3779b9;
  }

  /** 0 ≤ x < 1. */
  next(): number {
    const s = (this.state[0] = (this.state[0] + 0x6d2b79f5) | 0);
    let t = Math.imul(s ^ (s >>> 15), s | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  /** `count` numbers 0–1 into `out`: for code that needs many at once (calls that return numbers may cost an object each). */
  fill(out: Float64Array, count = out.length): Float64Array {
    let s = this.state[0];
    for (let i = 0; i < count; i += 1) {
      s = (s + 0x6d2b79f5) | 0;
      let t = Math.imul(s ^ (s >>> 15), s | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      out[i] = ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    }
    this.state[0] = s;
    return out;
  }

  /** −1 ≤ x < 1. */
  signed(): number {
    return this.next() * 2 - 1;
  }

  /** About normal, −1…1, most near 0: the mean of two. */
  middle(): number {
    return this.next() + this.next() - 1;
  }
}
