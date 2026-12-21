import { describe, expect, it, vi } from "vitest";
import { applyFrame, encodeFrame, parseFrame, parseStored, STORED_BANDS, toBase64, toText } from "./codec";
import { applyBandMap, bandLevel, createBandMap } from "./features";
import { BANDS, createFrame, type AnalysisFrame } from "./frame";
import { AnalysisHub, PAUSE_DECAY_S } from "./hub";
import { createDemoSource, DEMO_BPM } from "./sources/demo";
import { createPcmSource, type Pcm } from "./sources/pcm";
import { createRemoteSource } from "./sources/remote";
import { createStoredSource } from "./sources/stored";
import type { AnalysisNeeds } from "./sources/types";
import { clicks, ManualClock, pcmOf, silence, sine } from "./testing";

const ALL: AnalysisNeeds = { spectrum: true, waveform: true, stereo: true, tempo: true, levels: true, fftSize: 4096 };

/** A hub on made-up sound, moved by hand. */
function rig(pcm: Pcm | "demo", needs: AnalysisNeeds = ALL, fps = 60) {
  const clock = new ManualClock();
  const source = pcm === "demo" ? createDemoSource() : { ...createPcmSource(pcm, "measured", "live") };
  const hub = new AnalysisHub({ clock, sources: [source] });
  if (pcm === "demo") hub.force("demo");
  const subscription = hub.subscribe(needs);
  let now = 1000;
  const beats: number[] = [];
  const onsets: number[] = [];
  const run = (seconds: number, each?: (frame: AnalysisFrame) => void) => {
    let frame = hub.frame(now);
    for (let i = 0; i < Math.round(seconds * fps); i += 1) {
      now += 1000 / fps;
      if (clock.isPlaying) clock.time += clock.speed / fps;
      frame = hub.frame(now);
      if (frame.beat) beats.push(clock.time);
      if (frame.onset) onsets.push(clock.time);
      each?.(frame);
    }
    return frame;
  };
  return { clock, hub, run, beats, onsets, subscription, now: () => now };
}

const loudestBand = (frame: AnalysisFrame) => frame.bands.indexOf(Math.max(...frame.bands));
const bandOf = (hz: number) => Math.floor((Math.log(hz / 30) / Math.log(16_000 / 30)) * BANDS);

describe("levels and bands", () => {
  it.each([60, 440, 1000, 5000, 12_000])("a %i Hz tone lands in its band", (hz) => {
    const frame = rig(sine(hz)).run(0.5);
    expect(Math.abs(loudestBand(frame) - bandOf(hz))).toBeLessThanOrEqual(1);
    const bin = frame.spectrum.indexOf(Math.max(...frame.spectrum));
    expect(Math.abs((bin * frame.sampleRate) / 2 / frame.bins - hz)).toBeLessThanOrEqual(frame.sampleRate / 2 / frame.bins);
    expect(frame.basis).toBe("measured");
  });

  it("puts bass, mid and treble where they belong", () => {
    const levels = (hz: number) => {
      const f = rig(sine(hz)).run(0.5);
      return [f.bassRaw, f.midRaw, f.trebleRaw];
    };
    const [bass, , bassTreble] = levels(70);
    expect(bass).toBeGreaterThan(0.8);
    expect(bassTreble).toBeLessThan(0.2);
    const [midBass, mid, midTreble] = levels(900);
    expect(mid).toBeGreaterThan(0.8);
    expect(midBass).toBeLessThan(0.3);
    expect(midTreble).toBeLessThan(0.3);
    expect(levels(8000)[2]).toBeGreaterThan(0.8);
  });

  it("measures rms, peak and loudness of a known tone", () => {
    const frame = rig(sine(1000, 0.5)).run(1.5);
    expect(frame.rms).toBeCloseTo(0.5 / Math.SQRT2, 2);
    expect(frame.peak).toBeCloseTo(0.5, 2);
    // A 1 kHz tone at −6 dBFS on both channels reads −6 LUFS.
    expect(frame.loudness!).toBeGreaterThan(-6.8);
    expect(frame.loudness!).toBeLessThan(-5.4);
    // Crest factor of a sine: 3 dB.
    expect(frame.dynamics).toBeCloseTo(3, 0);
  });

  it("hears where the sound is", () => {
    expect(rig(sine(500, 0.5, 0)).run(1).balance).toBeLessThan(-0.95);
    expect(rig(sine(500, 0, 0.5)).run(1).balance).toBeGreaterThan(0.95);
    const mono = rig(sine(500)).run(1);
    expect(mono.balance).toBeCloseTo(0, 2);
    expect(mono.width).toBeLessThan(0.02);
    const wide = rig(pcmOf((t) => 0.4 * Math.sin(2 * Math.PI * 500 * t), (t) => 0.4 * Math.sin(2 * Math.PI * 707 * t))).run(1);
    expect(wide.width).toBeGreaterThan(0.8);
    expect(wide.hasStereo).toBe(true);
  });

  it("lets quiet songs move as much as loud ones, but doesn't blow up noise", () => {
    const pulse = (level: number) => pcmOf((t) => level * (0.55 + 0.45 * Math.sin(2 * Math.PI * 0.8 * t)) * Math.sin(2 * Math.PI * 70 * t));
    const range = (level: number) => {
      const r = rig(pulse(level));
      r.run(6);
      let lo = 1;
      let hi = 0;
      r.run(3, (f) => {
        lo = Math.min(lo, f.bass);
        hi = Math.max(hi, f.bass);
      });
      return [lo, hi];
    };
    const loud = range(0.8);
    const quiet = range(0.05);
    expect(loud[1]).toBeGreaterThan(0.85);
    expect(quiet[1]).toBeGreaterThan(0.85);
    expect(quiet[1] - quiet[0]).toBeGreaterThan(0.4);
    expect(range(0.0004)[1]).toBeLessThan(0.3);
  });

  it("reads a frequency range for mappings", () => {
    const frame = rig(sine(2000)).run(0.6);
    expect(bandLevel(frame, 1800, 2200)).toBeGreaterThan(0.6);
    expect(bandLevel(frame, 60, 90)).toBeLessThan(0.35);
  });

  it("maps bars onto a spectrum without steps at the bottom", () => {
    const spectrum = new Float32Array(1024);
    for (let i = 0; i < 1024; i += 1) spectrum[i] = i / 1024;
    const map = createBandMap(96, 1024, 48_000, { tilt: 0 });
    const out = new Float32Array(96);
    applyBandMap(map, spectrum, out);
    for (let i = 1; i < 96; i += 1) expect(out[i]).toBeGreaterThanOrEqual(out[i - 1]);
    expect(new Set([...out.subarray(0, 12)].map((v) => v.toFixed(6))).size).toBeGreaterThan(8);
  });
});

describe("tempo and beats (estimates)", () => {
  it.each([
    [90, 60],
    [120, 60],
    [174, 60],
    [128, 30],
    [100, 144],
  ])("finds %i BPM at %i frames a second", (bpm, fps) => {
    const r = rig(clicks(bpm), ALL, fps);
    const frame = r.run(12);
    expect(frame.bpm).not.toBeNull();
    expect(Math.abs(frame.bpm! / bpm - 1)).toBeLessThan(0.02);
    expect(frame.bpmConfidence).toBeGreaterThan(0.5);
    expect(frame.beatBasis).toBe("estimated");
    // Once it follows, one beat per click, close to it.
    const period = 60 / bpm;
    const late = r.beats.filter((t) => t > 8);
    expect(late.length).toBeGreaterThanOrEqual(Math.floor(4 / period) - 1);
    expect(late.length).toBeLessThanOrEqual(Math.ceil(4 / period) + 1);
    for (const t of late) {
      const off = Math.abs((((t % period) + period * 1.5) % period) - period / 2);
      expect(off).toBeLessThan(0.07);
    }
  });

  it("hears onsets, once each", () => {
    const r = rig(clicks(100));
    r.run(8);
    const heard = r.onsets.filter((t) => t > 1);
    expect(heard.length).toBeGreaterThanOrEqual(11);
    expect(heard.length).toBeLessThanOrEqual(13);
  });

  it("finds the sample signal's tempo", () => {
    const frame = rig("demo").run(12);
    expect(Math.abs(frame.bpm! / DEMO_BPM - 1)).toBeLessThan(0.02);
    expect(frame.basis).toBe("simulated");
    expect(frame.beatBasis).toBe("simulated");
  });

  it("starts over after a seek without a false beat, and goes on over a crossfade", () => {
    const r = rig(clicks(120));
    r.run(10);
    expect(r.hub.frame(r.now()).bpm).toBeCloseTo(120, 0);
    r.clock.track = "next";
    r.run(1);
    expect(r.hub.frame(r.now()).bpm).toBeCloseTo(120, 0);
    r.beats.length = 0;
    r.clock.time = 60.3;
    r.run(0.25);
    expect(r.beats).toEqual([]);
    expect(r.hub.frame(r.now()).bpm).toBeNull();
  });
});

describe("the hub", () => {
  it("knows silence from nothing to analyse", () => {
    const quiet = rig(silence()).run(1);
    expect(quiet.basis).toBe("measured");
    expect(quiet.rms).toBe(0);
    const clock = new ManualClock();
    const hub = new AnalysisHub({ clock });
    hub.subscribe(ALL);
    hub.frame(0);
    expect(hub.frame(16).basis).toBe("none");
    expect(hub.status().source).toBeNull();
  });

  it("computes a moment once and gives it to everybody", () => {
    const pcm = createPcmSource(sine(440), "measured", "live");
    const read = vi.spyOn(pcm, "read");
    const hub = new AnalysisHub({ clock: new ManualClock(), sources: [pcm] });
    hub.subscribe(ALL);
    hub.subscribe({ levels: true, fftSize: 1024 });
    const a = hub.frame(100);
    const b = hub.frame(100);
    expect(a).toBe(b);
    expect(read).toHaveBeenCalledTimes(1);
    expect(a.bins).toBe(2048);
  });

  it("connects its source only while somebody reacts to sound", () => {
    const pcm = createPcmSource(sine(440), "measured", "live");
    const open = vi.spyOn(pcm, "open");
    const close = vi.spyOn(pcm, "close");
    const hub = new AnalysisHub({ clock: new ManualClock(), sources: [pcm] });
    const still = hub.subscribe({});
    hub.frame(0);
    expect(open).not.toHaveBeenCalled();
    const first = hub.subscribe({ levels: true });
    const second = hub.subscribe({ spectrum: true });
    expect(open).toHaveBeenCalled();
    first.stop();
    expect(close).not.toHaveBeenCalled();
    second.stop();
    expect(close).toHaveBeenCalledTimes(1);
    still.stop();
  });

  it("falls to zero after a pause and then stands still", () => {
    const r = rig(sine(100));
    expect(r.run(1).bass).toBeGreaterThan(0.5);
    r.clock.isPlaying = false;
    const half = r.run(PAUSE_DECAY_S / 2);
    expect(half.bass).toBeGreaterThan(0.1);
    expect(half.bass).toBeLessThan(0.8);
    const after = r.run(PAUSE_DECAY_S);
    expect(after.bass).toBe(0);
    expect(Math.max(...after.spectrum)).toBe(0);
    expect(r.hub.idle).toBe(true);
    r.clock.isPlaying = true;
    expect(r.run(0.5).bass).toBeGreaterThan(0.5);
  });

  it("allocates no arrays per frame", () => {
    const r = rig(clicks(120));
    r.run(1);
    const made = vi.fn();
    const originals = { Float32Array: globalThis.Float32Array, Float64Array: globalThis.Float64Array, Uint8Array: globalThis.Uint8Array };
    for (const [name, original] of Object.entries(originals))
      vi.stubGlobal(
        name,
        new Proxy(original, {
          construct(target, args) {
            made(name);
            return Reflect.construct(target, args) as object;
          },
        }),
      );
    r.run(10);
    vi.unstubAllGlobals();
    expect(made).not.toHaveBeenCalled();
  });

  it("turns to the stored analysis when the sound goes elsewhere or only silence arrives", () => {
    const clock = new ManualClock();
    let level = 0.5;
    const pcm = createPcmSource(pcmOf((t) => level * Math.sin(2 * Math.PI * 100 * t)), "measured", "live");
    const stored = createStoredSource();
    const hub = new AnalysisHub({ clock, sources: [pcm, stored] });
    hub.subscribe(ALL);
    let now = 0;
    const run = (seconds: number) => {
      for (let i = 0; i < seconds * 60; i += 1) {
        now += 1000 / 60;
        clock.time += 1 / 60;
        hub.frame(now);
      }
      return hub.frame(now);
    };
    expect(run(1).basis).toBe("measured");
    stored.setAnalysis("track", storedOf(60));
    expect(run(0.5).basis).toBe("measured");
    level = 0;
    expect(run(3).basis).toBe("stored");
    level = 0.5;
    expect(run(1.5).basis).toBe("measured");
    clock.heard = false;
    clock.track = "track";
    stored.setAnalysis("track", storedOf(60));
    expect(run(0.5).basis).toBe("stored");
    expect(hub.status().reason).toContain("Sonara’s player");
    // Another song's analysis is never used.
    clock.track = "other";
    expect(run(1).basis).toBe("none");
  });

  it("delays what can't delay itself", () => {
    const clock = new ManualClock();
    let now = 0;
    const remote = createRemoteSource({ now: () => now });
    const hub = new AnalysisHub({ clock, sources: [remote] });
    hub.subscribe(ALL);
    const loud = { ...createFrame(512), bass: 1, basis: "measured" as const, playing: true };
    remote.push(encodeFrame({ ...loud, bass: 0, seq: 1 }, { levels: true, bands: true, beats: true }));
    hub.setOffset(200);
    const step = () => {
      now += 1000 / 60;
      clock.time += 1 / 60;
      return hub.frame(now);
    };
    for (let i = 0; i < 30; i += 1) step();
    remote.push(encodeFrame({ ...loud, seq: 2 }, { levels: true, bands: true, beats: true }));
    for (let i = 0; i < 9; i += 1) step();
    expect(step().bass).toBeLessThan(0.05);
    for (let i = 0; i < 20; i += 1) step();
    expect(step().bass).toBeGreaterThan(0.5);
  });
});

function storedOf(seconds: number) {
  const frames = seconds * 20;
  const bands = new Uint8Array(frames * STORED_BANDS).fill(150);
  const flat = new Uint8Array(frames).fill(100);
  const beats = Array.from({ length: seconds * 2 }, (_, i) => i / 2);
  return parseStored({
    version: 1,
    fps: 20,
    frames,
    covers_ms: seconds * 1000,
    bands: toBase64(bands),
    levels: toBase64(flat),
    onsets: beats,
    beats,
    bpm: 120,
    bpm_confidence: 0.8,
    sections: [{ start: 0, end: seconds, kind: "section", energy: 0.5 }],
  });
}

describe("on the wire", () => {
  it("keeps levels, bands, waveform and tempo over a socket", () => {
    const from = rig("demo").run(6);
    const message = toText(encodeFrame(from, { levels: true, bands: true, beats: true, waveform: true }));
    const text = JSON.stringify(message);
    expect(text.length).toBeLessThan(700);
    const back = parseFrame(JSON.parse(text))!;
    const to = createFrame(2048);
    applyFrame(back, to);
    expect(to.bass).toBeCloseTo(from.bass, 1);
    expect(to.balance).toBeCloseTo(from.balance, 1);
    for (let i = 0; i < BANDS; i += 1) expect(to.bands[i]).toBeCloseTo(from.bands[i], 1);
    expect(to.bpm).toBeCloseTo(from.bpm!, 1);
  });

  it("refuses what isn't a frame or an envelope", () => {
    for (const bad of [null, 5, "x", {}, { type: "frame" }, { type: "frame", n: Number.NaN, p: 0 }]) expect(parseFrame(bad)).toBeNull();
    expect(parseFrame({ type: "frame", n: 1, p: 1, bd: "????", lv: "AA" })!.bd).toBeUndefined();
    for (const bad of [null, {}, { fps: 20, frames: 1e9 }, { fps: 20, frames: 4, bands: "AAAA", levels: "AAAA" }]) expect(parseStored(bad)).toBeNull();
    expect(storedOf(4)!.beats).toHaveLength(8);
  });

  it("plays stored beats at their place", () => {
    const clock = new ManualClock();
    const stored = createStoredSource();
    stored.setAnalysis("track", storedOf(30));
    const hub = new AnalysisHub({ clock, sources: [stored] });
    hub.subscribe(ALL);
    const beats: number[] = [];
    let now = 0;
    for (let i = 0; i < 300; i += 1) {
      now += 1000 / 60;
      clock.time += 1 / 60;
      const frame = hub.frame(now);
      if (frame.beat) beats.push(clock.time);
    }
    expect(beats.length).toBeGreaterThanOrEqual(9);
    for (const t of beats) expect((t * 2) % 1).toBeLessThan(0.05);
    expect(hub.frame(now).section?.kind).toBe("section");
    expect(hub.frame(now).beatBasis).toBe("estimated");
  });
});

describe("loudness against known tones", () => {
  // EBU Tech 3341: a 1 kHz sine at −23 dBFS on both channels reads −23 LUFS. Elsewhere the K weighting counts:
  // +4 dB for high tones, less for very low ones (100 Hz: -1.2 dB), and -0.7 for all, which 1 kHz makes up for.
  it.each([
    [1000, -23, -23],
    [1000, -36, -36],
    [100, -20, -21.9],
    [10_000, -23, -19.7],
  ])("a %i Hz tone at %i dBFS reads %f LUFS", (hz, dbfs, lufs) => {
    for (const fftSize of [2048, 8192]) {
      const level = 10 ** (dbfs / 20);
      const frame = rig(sine(hz, level), { ...ALL, fftSize }).run(4);
      expect(Math.abs(frame.loudness! - lufs)).toBeLessThan(0.5);
    }
  });

  it("counts one channel half", () => {
    const both = rig(sine(1000, 0.1)).run(4).loudness!;
    const one = rig(sine(1000, 0.1, 0)).run(4).loudness!;
    expect(both - one).toBeCloseTo(3, 1);
  });
});

describe("calmer values for few frames a second", () => {
  it("falls slower with more smoothing, the same at every frame rate", () => {
    const burst = pcmOf((t) => (t < 1 ? 0.5 * Math.sin(2 * Math.PI * 1000 * t) : 0));
    const left = (fps: number, smoothing: number) => {
      const r = rig(burst, { ...ALL, fftSize: 2048, smoothing }, fps);
      r.run(1);
      const from = Math.max(...r.run(0.1).bands);
      return Math.max(...r.run(0.2).bands) / from;
    };
    expect(left(60, 2)).toBeGreaterThan(left(60, 1) * 1.5);
    expect(left(30, 1)).toBeCloseTo(left(120, 1), 1);
  });
});
