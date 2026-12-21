/** Made-up sounds with known answers, for tests and the lab. */
import { STORED_BANDS, type StoredAnalysis } from "./codec";
import { createBandMap } from "./features";
import { Fft } from "./fft";
import { MAX_HZ, MIN_HZ } from "./frame";
import { storedByte } from "./sources/stored";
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

// ---------------------------------------------------------------------------------------------------------------------
// Pieces of music with a known beat, for judging onsets and tempo

const TAU = Math.PI * 2;
const hz = (midi: number) => 440 * Math.pow(2, (midi - 69) / 12);

type Kind = "kick" | "snare" | "hat" | "low" | "chord" | "note";
interface Hit {
  time: number;
  kind: Kind;
  level: number;
  midi: number;
}

/** What one hit sounds like `t` seconds after it began. */
function voice(hit: Hit, t: number, n: number): number {
  const { kind, midi, level } = hit;
  switch (kind) {
    case "kick":
      return t > 0.35 ? 0 : level * 0.6 * Math.exp(-t * 12) * Math.sin(TAU * (47 * t + (110 / 34) * (1 - Math.exp(-34 * t))));
    case "snare":
      return t > 0.3 ? 0 : level * 0.28 * Math.exp(-t * 18) * (white(n) * 0.8 + 0.6 * Math.sin(TAU * 185 * t));
    case "hat":
      return t > 0.12 ? 0 : level * 0.07 * Math.exp(-t * 60) * (white(n) - white(n - 1));
    default: {
      // A struck string: overtones that die away sooner the higher they are.
      const f = hz(midi);
      const length = kind === "low" ? 0.9 : 1.6;
      if (t > length) return 0;
      const shape = Math.min(1, t * 250) * Math.exp((-t * 3.2) / length) * (1 - t / length);
      return level * (kind === "low" ? 0.24 : 0.1) * shape * (Math.sin(TAU * f * t) + 0.5 * Math.exp(-t * 3) * Math.sin(TAU * 2 * f * t) + 0.25 * Math.exp(-t * 6) * Math.sin(TAU * 3 * f * t));
    }
  }
}

/** Mixes hits (any order) over a bed of sustained sound. */
function piece(hits: Hit[], bed: Sample = () => 0, sampleRate = 44_100): Pcm {
  const sorted = [...hits].sort((a, b) => a.time - b.time);
  let first = 0;
  let last = -1;
  return pcmOf(
    (t, n) => {
      if (n < last) first = 0;
      last = n;
      while (first < sorted.length && sorted[first].time < t - 1.7) first += 1;
      let sum = bed(t, n);
      for (let i = first; i < sorted.length && sorted[i].time <= t; i += 1) sum += voice(sorted[i], t - sorted[i].time, n);
      return sum;
    },
    undefined,
    sampleRate,
  );
}

const pads: Sample = (t) => {
  const chord = [57, 60, 64, 67];
  let sum = 0;
  for (let k = 0; k < chord.length; k += 1) {
    const f = hz(chord[(k + Math.floor(t / 8)) % 4] - 12 * (k % 2));
    const swell = 0.5 - 0.5 * Math.cos(TAU * (0.05 + 0.013 * k) * t + k * 1.7);
    sum += swell * (Math.sin(TAU * f * t) + 0.4 * Math.sin(TAU * 2.003 * f * t) + 0.2 * Math.sin(TAU * 2.997 * f * t));
  }
  return 0.07 * sum;
};

export interface Material {
  pcm: Pcm;
  /** Where a listener would clap, seconds; empty = there is no beat. */
  beats: number[];
  /** Null: none, or it changes all the time. */
  bpm: number | null;
}

/** One bar as a drum machine would show it: a character per step. `x` loud, `o` soft. */
function pattern(bpm: number, seconds: number, beatsPerBar: number, steps: number, lanes: Partial<Record<Kind, string>>, options: { swing?: number; loose?: number; bed?: Sample } = {}): Material {
  const beat = 60 / bpm;
  const bar = beat * beatsPerBar;
  const hits: Hit[] = [];
  const roots = [45, 41, 48, 43];
  for (let b = 0; b * bar < seconds; b += 1)
    for (const [kind, lane] of Object.entries(lanes) as [Kind, string][])
      for (let s = 0; s < steps; s += 1) {
        const mark = lane.replaceAll(" ", "")[s];
        if (mark !== "x" && mark !== "o") continue;
        const swung = s % 2 ? ((options.swing ?? 0) * bar) / steps : 0;
        const human = (options.loose ?? 0) * white(b * 977 + s * 31 + kind.length * 7);
        const time = b * bar + (s * bar) / steps + swung + human;
        const midi = kind === "low" ? roots[b % 4] - 12 : kind === "chord" ? roots[b % 4] + 16 : roots[b % 4] + 12 + [0, 3, 7, 12, 10, 7][s % 6];
        hits.push({ time, kind, level: mark === "x" ? 1 : 0.5, midi });
        if (kind === "chord") hits.push({ time, kind, level: mark === "x" ? 0.9 : 0.45, midi: midi + 3 }, { time, kind, level: mark === "x" ? 0.8 : 0.4, midi: midi + 7 });
      }
  return { pcm: piece(hits, options.bed), beats: Array.from({ length: Math.floor(seconds / beat) }, (_, i) => i * beat), bpm };
}

/** Notes on a beat that hurries and drags. */
function rubato(seconds: number): Material {
  const hits: Hit[] = [];
  const beats: number[] = [];
  let t = 0;
  for (let i = 0; t < seconds; i += 1) {
    beats.push(t);
    hits.push({ time: t, kind: "low", level: 0.7, midi: [45, 52, 57, 48][i % 4] - 12 }, { time: t, kind: "note", level: 1, midi: [69, 72, 76, 71, 67, 74][i % 6] });
    const beat = 60 / (74 + 20 * Math.sin(i * 0.55) + 9 * white(i * 13));
    if (i % 3 !== 1) hits.push({ time: t + beat * (0.5 + 0.06 * white(i)), kind: "note", level: 0.7, midi: [64, 67, 60][i % 3] });
    t += beat;
  }
  return { pcm: piece(hits), beats, bpm: null };
}

/** Bursts like syllables, never even. */
function speech(seconds: number): Material {
  const hits: number[] = [];
  let t = 0.1;
  for (let i = 0; t < seconds; i += 1) {
    hits.push(t);
    t += 0.13 + 0.16 * Math.abs(white(i * 71)) + (i % 7 === 6 ? 0.35 + 0.5 * Math.abs(white(i)) : 0);
  }
  const pitch = (x: number) => 130 + 25 * Math.sin(x * 2.1) + 12 * Math.sin(x * 5.3);
  let at = 0;
  let last = -1;
  const pcm = pcmOf(
    (x, n) => {
      if (n < last) at = 0;
      last = n;
      while (at < hits.length - 1 && hits[at + 1] <= x) at += 1;
      const since = x - hits[at];
      if (since < 0 || since > 0.3) return 0;
      const shape = Math.min(1, since * 45) * Math.exp(-since * 11);
      let sum = 0;
      for (let k = 1; k < 9; k += 1) sum += (Math.sin(TAU * k * pitch(x) * x) / k) * (k === 3 + (at % 4) ? 2 : 1);
      return shape * (0.12 * sum + 0.05 * white(n) * (at % 3 === 0 ? 1 : 0.2));
    },
    undefined,
    44_100,
  );
  return { pcm, beats: [], bpm: null };
}

const bed = (level: number): Sample => (t, n) => level * pads(t, n);

export const MATERIAL: Record<string, (seconds: number) => Material> = {
  floor: (s) => pattern(126, s, 4, 16, { kick: "x... x... x... x...", hat: "..x. ..x. ..x. ..xo", snare: ".... x... .... x...", low: "..x. ..x. ..x. ..x." }, { bed: bed(0.7) }),
  rock: (s) => pattern(104, s, 4, 8, { kick: "x. .x x. ..", snare: ".. x. .. x.", hat: "xo xo xo xo", low: "xx xx xx xx", chord: "x. .. x. .." }, { loose: 0.008 }),
  broken: (s) => pattern(92, s, 4, 16, { kick: "x..x ..x. ..x. .o..", snare: ".... x..o .o.. x...", hat: "x.xo x.x. xox. x.xo", low: "x..x .... ..x. ...." }, { swing: 0.18, loose: 0.006 }),
  jungle: (s) => pattern(174, s, 4, 16, { kick: "x... .... ..x. ....", snare: ".... x..o .o.. x..o", hat: "x.x. x.x. x.x. x.x.", low: "x... ..x. .... x..." }, { bed: bed(0.5) }),
  waltz: (s) => pattern(138, s, 3, 6, { low: "x. .. ..", chord: ".. o. o.", note: "x. .x x." }),
  waltzdrums: (s) => pattern(96, s, 3, 12, { kick: "x... .... ....", snare: ".... x... x...", hat: "x.o. x.o. x.o." }),
  sixeight: (s) => pattern(72, s, 2, 6, { kick: "x.. ...", snare: "... x..", hat: "xoo xoo", low: "x.o x.." }),
  ballad: (s) => pattern(66, s, 4, 8, { kick: "x. .. x. ..", snare: ".. x. .. x.", hat: "o. o. o. o.", chord: "x. .. x. ..", note: "x. xx x. x." }, { loose: 0.01 }),
  piano: (s) => pattern(112, s, 4, 8, { low: "x. .. x. ..", note: "xo xo xo xo" }, { loose: 0.012 }),
  rubato,
  ambient: () => ({ pcm: pcmOf(pads, (t, n) => 0.9 * pads(t + 0.013, n), 44_100), beats: [], bpm: null }),
  tremolo: () => ({ pcm: pcmOf((t, n) => pads(t, n) * (0.75 + 0.25 * Math.sin(TAU * 5.6 * t + 0.6 * Math.sin(TAU * 0.4 * t))), undefined, 44_100), beats: [], bpm: null }),
  rain: () => ({ pcm: pcmOf((_t, n) => 0.06 * (white(n) + white(n - 1) + white(n - 2)) + (Math.abs(white(Math.floor(n / 97))) > 0.996 ? 0.1 * white(n) : 0), undefined, 44_100), beats: [], bpm: null }),
  speech,
};

/** The stored analysis a server would make of these samples (simplified: one window per value). */
export function storedOf(pcm: Pcm, seconds: number, known: { beats?: number[]; bpm?: number | null; onsets?: number[] } = {}): StoredAnalysis {
  const fps = 20;
  const size = 2048;
  const frames = Math.floor(seconds * fps) + 1;
  const make = () => new Uint8Array(frames);
  const out = { bands: new Uint8Array(frames * STORED_BANDS), levels: make(), peaks: make(), balance: make(), width: make(), flux: make(), centroid: make(), loudness: make() };
  const fft = new Fft(size);
  const left = new Float32Array(size);
  const right = new Float32Array(size);
  const dbL = new Float32Array(size / 2);
  const dbR = new Float32Array(size / 2);
  const { edges } = createBandMap(STORED_BANDS, size / 2, pcm.sampleRate, { from: MIN_HZ, to: MAX_HZ });
  for (let i = 0; i < frames; i += 1) {
    pcm.render(Math.round((i / fps) * pcm.sampleRate) - size / 2, size, left, right, 0);
    fft.decibels(left, dbL);
    fft.decibels(right, dbR);
    let [ll, rr, lr, peak] = [0, 0, 0, 0];
    for (let k = 0; k < size; k += 1) {
      ll += left[k] ** 2;
      rr += right[k] ** 2;
      lr += left[k] * right[k];
      peak = Math.max(peak, Math.abs(left[k]), Math.abs(right[k]));
    }
    for (let b = 0; b < STORED_BANDS; b += 1) {
      let power = 0;
      let bins = 0;
      for (let k = Math.floor(edges[b]); k < Math.max(Math.floor(edges[b]) + 1, edges[b + 1]) && k < size / 2; k += 1, bins += 1) power += (10 ** (dbL[k] / 10) + 10 ** (dbR[k] / 10)) / 2;
      out.bands[i * STORED_BANDS + b] = storedByte(power / Math.max(1, bins));
    }
    const rms = Math.sqrt((ll + rr) / (2 * size));
    const [l, r] = [Math.sqrt(ll), Math.sqrt(rr)];
    out.levels[i] = Math.round(255 * Math.sqrt(rms));
    out.peaks[i] = Math.round(255 * Math.sqrt(Math.min(1, peak)));
    out.balance[i] = ll + rr > 1e-6 ? Math.round(128 + (127 * (r - l)) / (l + r)) : 128;
    out.width[i] = ll + rr > 1e-6 ? Math.round(255 * Math.min(1, Math.max(0, 1 - (2 * lr) / (ll + rr)))) : 0;
    out.centroid[i] = 110;
    // Good enough for pictures: a mix with its bass weighs about 1 LU less.
    out.loudness[i] = rms > 1e-3 ? Math.max(1, Math.round((255 * (20 * Math.log10(rms) + 70)) / 70)) : 0;
  }
  const { beats = [], bpm = null, onsets = beats } = known;
  return { version: 1, fps, frames, covers_ms: seconds * 1000, ...out, onsets, beats, bpm, bpm_confidence: bpm ? 0.9 : 0, sections: [{ start: 0, end: seconds, kind: "section", energy: 0.8, confidence: 1 }] };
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
