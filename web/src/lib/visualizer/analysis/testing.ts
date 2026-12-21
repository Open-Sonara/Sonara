/** Made-up sounds with known answers, for tests and the lab. */
import type { Pcm } from "./sources/pcm";
import type { Clock } from "./sources/types";

type Sample = (t: number, n: number) => number;

/** Samples from functions of time (seconds); `right` defaults to `left`. */
export function pcmOf(left: Sample, right: Sample = left, sampleRate = 48_000): Pcm {
  return {
    sampleRate,
    render(from, count, l, r, at) {
      for (let i = 0; i < count; i += 1) {
        const n = from + i;
        l[at + i] = n < 0 ? 0 : left(n / sampleRate, n);
        r[at + i] = n < 0 ? 0 : right(n / sampleRate, n);
      }
    },
  };
}

export const silence = (): Pcm => pcmOf(() => 0);
export const sine = (hz: number, left = 0.5, right = left): Pcm => pcmOf(
  (t) => left * Math.sin(2 * Math.PI * hz * t),
  (t) => right * Math.sin(2 * Math.PI * hz * t),
);

function white(n: number): number {
  let x = Math.imul(n ^ 0x9e3779b9, 0x85ebca6b);
  x ^= x >>> 13;
  x = Math.imul(x, 0xc2b2ae35);
  x ^= x >>> 16;
  return (x | 0) / 2147483648;
}

/** Short noise bursts at a tempo, over a quiet tone. */
export function clicks(bpm: number, options: { offset?: number; level?: number } = {}): Pcm {
  const period = 60 / bpm;
  const { offset = 0, level = 0.6 } = options;
  return pcmOf((t, n) => {
    const since = (((t - offset) % period) + period) % period;
    return (t >= offset && since < 0.03 ? level * Math.exp(-since * 160) * (white(n) * 0.6 + Math.sin(2 * Math.PI * 90 * since)) : 0) + 0.004 * Math.sin(2 * Math.PI * 220 * t);
  });
}

/** 30 Hz to 16 kHz in `seconds`, again and again. */
export function sweep(seconds = 10): Pcm {
  const ratio = 16_000 / 30;
  return pcmOf((t) => {
    const x = t % seconds;
    return 0.4 * Math.sin(((2 * Math.PI * 30 * seconds) / Math.log(ratio)) * (Math.pow(ratio, x / seconds) - 1));
  });
}

/** A clock tests and the lab move by hand. */
export class ManualClock implements Clock {
  time = 0;
  isPlaying = true;
  speed = 1;
  length = 240;
  track: string | null = "track";
  heard = true;
  position = () => (this.track === null ? null : this.time);
  duration = () => this.length;
  playing = () => this.isPlaying;
  rate = () => this.speed;
  trackId = () => this.track;
  audible = () => this.heard;
}
