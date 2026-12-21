/** Onsets and tempo, held to made-up music with known beats. The numbers are looser than what it measures today. */
import { describe, expect, it } from "vitest";
import { AnalysisHub } from "./hub";
import { createPcmSource, type Pcm } from "./sources/pcm";
import { TEMPO_LOCK } from "./tempo";
import { ManualClock, MATERIAL, pcmOf } from "./testing";

/** Plays a piece and notes what is heard after `settle` seconds. */
function listen(pcm: Pcm, seconds: number, { fps = 60, fftSize = 4096, settle = 10 } = {}) {
  const clock = new ManualClock();
  const hub = new AnalysisHub({ clock, sources: [createPcmSource(pcm, "measured", "live")] });
  hub.subscribe({ levels: true, tempo: true, fftSize });
  const beats: number[] = [];
  const onsets: number[] = [];
  const tempos: number[] = [];
  let frames = 0;
  let now = 1000;
  for (let i = 0; i < seconds * fps; i += 1) {
    now += 1000 / fps;
    clock.time += 1 / fps;
    const frame = hub.frame(now);
    if (clock.time < settle) continue;
    frames += 1;
    if (frame.beat) beats.push(clock.time);
    if (frame.onset) onsets.push(clock.time);
    if (frame.bpm !== null && frame.bpmConfidence >= TEMPO_LOCK) tempos.push(frame.bpm);
  }
  tempos.sort((a, b) => a - b);
  return { beats, onsets, bpm: tempos[tempos.length >> 1] ?? null, locked: tempos.length / frames, seconds: seconds - settle };
}

const distance = (list: number[], t: number) => list.reduce((best, x) => Math.min(best, Math.abs(x - t)), Infinity);

describe("music with a beat", { timeout: 30_000 }, () => {
  it.each(["floor", "rock", "broken", "jungle", "waltz", "waltzdrums", "sixeight", "ballad", "piano"])("follows %s", (name) => {
    const seconds = 16;
    const piece = MATERIAL[name](seconds);
    const heard = listen(piece.pcm, seconds);
    expect(Math.abs(heard.bpm! / piece.bpm! - 1)).toBeLessThan(0.02);
    expect(heard.locked).toBeGreaterThan(0.8);
    const real = piece.beats.filter((t) => t > 10.1 && t < seconds - 0.1);
    expect(real.filter((t) => distance(heard.beats, t) < 0.07).length / real.length).toBeGreaterThan(0.85);
    expect(heard.beats.filter((t) => distance(piece.beats, t) < 0.07).length / heard.beats.length).toBeGreaterThan(0.85);
  });

  it.each([
    ["floor", 30, 2048],
    ["ballad", 30, 2048],
    ["piano", 24, 2048],
    ["rock", 144, 8192],
  ] as const)("follows %s at %i frames a second, %i points", (name, fps, fftSize) => {
    const piece = MATERIAL[name](15);
    const heard = listen(piece.pcm, 15, { fps, fftSize });
    expect(Math.abs(heard.bpm! / piece.bpm! - 1)).toBeLessThan(0.02);
    expect(heard.locked).toBeGreaterThan(0.7);
  });

  it("hears a quiet song like a loud one", () => {
    const { pcm } = MATERIAL.floor(15);
    const quiet: Pcm = {
      sampleRate: pcm.sampleRate,
      render(from, count, left, right, at) {
        pcm.render(from, count, left, right, at);
        for (let i = at; i < at + count; i += 1) {
          left[i] *= 0.05;
          right[i] *= 0.05;
        }
      },
    };
    const loud = listen(pcm, 15);
    const soft = listen(quiet, 15);
    expect(soft.bpm).toBeCloseTo(loud.bpm!, 0);
    expect(Math.abs(soft.onsets.length - loud.onsets.length)).toBeLessThanOrEqual(2);
  });
});

describe("music without a beat", { timeout: 30_000 }, () => {
  it.each(["ambient", "tremolo", "rain"])("doesn't invent one for %s", (name) => {
    const heard = listen(MATERIAL[name](24).pcm, 24);
    expect(heard.locked).toBeLessThan(0.1);
    expect(heard.beats.length / heard.seconds).toBeLessThan(0.15);
  });

  it("isn't sure of a tempo that hurries and drags, or of speech", () => {
    expect(listen(MATERIAL.rubato(24).pcm, 24).locked).toBeLessThan(0.5);
    expect(listen(MATERIAL.speech(24).pcm, 24).locked).toBeLessThan(0.35);
  });

  it("hears nothing in a steady tone and in hiss at the edge of silence", () => {
    const tone = listen(pcmOf((t) => 0.4 * Math.sin(2 * Math.PI * 220 * t)), 14, { settle: 1 });
    expect(tone.onsets).toHaveLength(0);
    expect(tone.beats).toHaveLength(0);
    const hiss = listen(pcmOf((t) => 0.0002 * Math.sin(1e7 * t * t)), 14, { settle: 1 });
    expect(hiss.beats).toHaveLength(0);
  });
});
