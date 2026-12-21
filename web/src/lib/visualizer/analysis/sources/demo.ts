/**
 * The sample signal: a short piece made up here, for previews and for editing without music. Always shown as
 * "sample signal" (basis `simulated`). Every sample is a function of its index, so the same moment always looks the
 * same: kick, hats, bass, chords, sounds that move from side to side, a quiet part and a drop, 64 seconds at 120 BPM.
 */
import { createPcmSource, type Pcm } from "./pcm";
import type { SignalSource } from "./types";

const RATE = 44_100;
export const DEMO_BPM = 120;
export const DEMO_SECONDS = 64;
const BEAT = 60 / DEMO_BPM;
const TAU = Math.PI * 2;

/** Deterministic noise, −1…1. */
function noise(n: number): number {
  let x = Math.imul(n ^ 0x5bd1e995, 0x27d4eb2d);
  x ^= x >>> 15;
  x = Math.imul(x, 0x85ebca6b);
  x ^= x >>> 13;
  return (x | 0) / 2147483648;
}

const hz = (midi: number) => 440 * Math.pow(2, (midi - 69) / 12);
/** Four bars: A minor, F, C, G. Bass note, then a triad. */
const CHORDS = [
  [33, 57, 60, 64],
  [29, 53, 57, 60],
  [36, 55, 60, 64],
  [31, 55, 59, 62],
].map((notes) => notes.map(hz));
/** The lead's notes in the drop, one per eighth. */
const LEAD = [76, 0, 72, 76, 79, 0, 76, 72, 74, 0, 71, 74, 79, 74, 0, 71].map((n) => (n ? hz(n) : 0));

interface Mix {
  kick: number;
  hats: number;
  bass: number;
  pads: number;
  lead: number;
  snare: number;
  riser: number;
}

/** Which instruments play at a moment of the piece. */
function arrange(t: number): Mix {
  if (t < 16) return { kick: 1, hats: t < 8 ? 0.6 : 1, bass: 1, pads: 0.55, lead: 0, snare: t < 8 ? 0 : 0.8, riser: 0 };
  if (t < 24) return { kick: 0, hats: 0.15, bass: 0.25, pads: 0.5, lead: 0, snare: 0, riser: 0 };
  if (t < 28) return { kick: 0, hats: 0.5, bass: 0.2, pads: 0.6, lead: 0, snare: 0.4, riser: (t - 24) / 4 };
  if (t < 48) return { kick: 1.1, hats: 1.1, bass: 1.15, pads: 0.7, lead: 0.8, snare: 1, riser: 0 };
  return { kick: 1, hats: 0.8, bass: 0.9, pads: 0.6, lead: 0.35, snare: 0.7, riser: 0 };
}

const demo: Pcm = {
  sampleRate: RATE,
  render(from, count, left, right, at) {
    let mix: Mix = arrange(0);
    let chord = CHORDS[0];
    for (let i = 0; i < count; i += 1) {
      const n = from + i;
      if (n < 0) {
        left[at + i] = right[at + i] = 0;
        continue;
      }
      const whole = n / RATE;
      const t = whole % DEMO_SECONDS;
      if (i % 64 === 0) {
        mix = arrange(t);
        chord = CHORDS[Math.floor(t / (4 * BEAT)) % 4];
      }
      const beat = t / BEAT;
      const inBeat = (beat % 1) * BEAT;
      const eighth = (beat * 2) % 1;
      const inEighth = eighth * (BEAT / 2);

      // Kick: a sine that falls from 150 to 48 Hz.
      let low = 0;
      if (mix.kick && inBeat < 0.32) low = 0.62 * mix.kick * Math.exp(-inBeat * 13) * Math.sin(TAU * (48 * inBeat + (102 / 32) * (1 - Math.exp(-32 * inBeat))));
      // Bass: off the beat, two harmonics, makes room for the kick.
      const duck = mix.kick ? 1 - 0.75 * Math.exp(-inBeat * 9) : 1;
      const root = chord[0] * 1.5 < 60 ? chord[0] * 2 : chord[0];
      const bass = 0.27 * mix.bass * duck * Math.min(1, inEighth * 90) * (Math.sin(TAU * root * t) + 0.45 * Math.sin(TAU * root * 2 * t) + 0.18 * Math.sin(TAU * root * 3 * t));

      // Chords: three notes with overtones, slowly moving between the sides.
      const swell = 0.75 + 0.25 * Math.sin(TAU * 0.11 * whole);
      let padL = 0;
      let padR = 0;
      for (let k = 1; k < 4; k += 1) {
        const f = chord[k];
        const voice = Math.sin(TAU * f * t) + 0.5 * Math.sin(TAU * 2.003 * f * t) + 0.28 * Math.sin(TAU * 3.001 * f * t) + 0.12 * Math.sin(TAU * 5.002 * f * t);
        const pan = 0.5 + 0.42 * Math.sin(TAU * (0.07 * whole + k / 3));
        padL += voice * (1 - pan);
        padR += voice * pan;
      }
      const pads = 0.055 * mix.pads * swell * duck;

      // Hats on eighths (louder off the beat), snare on two and four.
      const crisp = noise(n) - noise(n - 1);
      const hat = 0.05 * mix.hats * (eighth < 0.999 && Math.floor(beat * 2) % 2 ? 1 : 0.55) * Math.exp(-inEighth * 70) * crisp;
      const side = Math.sin(TAU * 0.23 * whole);
      let snare = 0;
      if (mix.snare && Math.floor(beat) % 2 === 1 && inBeat < 0.3) snare = 0.17 * mix.snare * Math.exp(-inBeat * 20) * (noise(n) * 0.8 + Math.sin(TAU * 190 * inBeat));
      const riser = mix.riser ? 0.07 * mix.riser * mix.riser * (noise(n) - 0.6 * noise(n - 1)) : 0;

      let lead = 0;
      if (mix.lead) {
        const step = Math.floor(beat * 2) % 16;
        const f = LEAD[step];
        if (f) lead = 0.075 * mix.lead * Math.exp(-inEighth * 7) * Math.min(1, inEighth * 200) * (Math.sin(TAU * f * t) + 0.4 * Math.sin(TAU * 2 * f * t) + 0.22 * Math.sin(TAU * 4 * f * t));
      }
      const pan = 0.5 + 0.4 * Math.sin(TAU * 0.31 * whole);

      const middle = low + bass + snare;
      left[at + i] = middle + pads * padL + hat * (1 - 0.6 * side) + riser + lead * (1 - pan) * 1.6;
      right[at + i] = middle + pads * padR + hat * (1 + 0.6 * side) + riser + lead * pan * 1.6;
    }
  },
};

export function createDemoSource(): SignalSource {
  return createPcmSource(demo, "simulated");
}

/** The sample signal as samples (the lab writes it to a file or plays it). */
export const demoPcm: Pcm = demo;
