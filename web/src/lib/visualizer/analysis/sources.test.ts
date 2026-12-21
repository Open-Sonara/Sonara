/** Sources that aren't the live sound: a stored analysis, another device; and the sentences about them. */
import { describe, expect, it } from "vitest";
import { encodeFrame, parseFrame, parseStored, toBase64, toText, type FrameMessage, type StoredAnalysis } from "./codec";
import { createFrame, type AnalysisFrame } from "./frame";
import { AnalysisHub } from "./hub";
import { createPcmSource } from "./sources/pcm";
import { createFollowClock, createRemoteSource } from "./sources/remote";
import { createStoredSource } from "./sources/stored";
import type { AnalysisNeeds, AnalysisSource } from "./sources/types";
import { ManualClock, MATERIAL, pcmOf, silence, sine, storedOf } from "./testing";
import { explain } from "./why";

const ALL: AnalysisNeeds = { spectrum: true, waveform: true, stereo: true, tempo: true, levels: true, fftSize: 2048 };

function hubWith(...sources: AnalysisSource[]) {
  const clock = new ManualClock();
  const hub = new AnalysisHub({ clock, sources });
  hub.subscribe(ALL);
  let now = 1000;
  const run = (seconds: number, each?: (frame: AnalysisFrame) => void, fps = 60) => {
    let frame = hub.frame(now);
    for (let i = 0; i < Math.round(seconds * fps); i += 1) {
      now += 1000 / fps;
      if (clock.isPlaying) clock.time += clock.speed / fps;
      frame = hub.frame(now);
      each?.(frame);
    }
    return frame;
  };
  return { clock, hub, run, now: () => now };
}

function stored(analysis: StoredAnalysis | null = null, trackId = "track") {
  const source = createStoredSource();
  if (analysis) source.setAnalysis(trackId, analysis);
  return source;
}

/** A second of nothing, then a loud hit at every half second. */
function hits(seconds: number, change: Partial<StoredAnalysis> = {}): StoredAnalysis {
  const frames = seconds * 20 + 1;
  const bands = new Uint8Array(frames * 16);
  const levels = new Uint8Array(frames);
  const onsets: number[] = [];
  for (let t = 1.01; t < seconds; t += 0.5) {
    onsets.push(t);
    for (let k = 0; k < 6; k += 1) {
      const i = Math.floor((t - 0.025) * 20) + 1 + k;
      if (i >= frames) break;
      bands.fill(220 - k * 30, i * 16, i * 16 + 6);
      levels[i] = 200 - k * 30;
    }
  }
  return { version: 1, fps: 20, frames, covers_ms: seconds * 1000, bands, levels, balance: new Uint8Array(frames).fill(128), flux: new Uint8Array(frames), centroid: new Uint8Array(frames), loudness: new Uint8Array(frames), onsets, beats: onsets, bpm: 120, bpm_confidence: 0.9, sections: [], ...change };
}

describe("the stored analysis", () => {
  it("reads levels on the scale the server writes", () => {
    const flat = (value: number) => new Uint8Array(101).fill(value);
    const { run } = hubWith(stored(hits(5, { levels: flat(128), peaks: flat(200), balance: flat(192), width: flat(51), loudness: flat(204), onsets: [], beats: [] })));
    const frame = run(2);
    expect(frame.basis).toBe("stored");
    expect(frame.rms).toBeCloseTo((128 / 255) ** 2, 4);
    expect(frame.peak).toBeCloseTo((200 / 255) ** 2, 4);
    expect(frame.balance).toBeCloseTo(64 / 127, 4);
    expect(frame.width).toBeCloseTo(0.2, 4);
    expect(frame.loudness).toBeCloseTo(-14, 4);
    expect(frame.dynamics).toBeCloseTo(20 * Math.log10((200 / 128) ** 2), 1);
    expect(frame.hasStereo).toBe(false);
    expect(frame.hasWaveform).toBe(false);
  });

  it("looks like the live analysis of the same sound", () => {
    const piece = MATERIAL.rock(12);
    const live = hubWith(createPcmSource(piece.pcm, "measured", "live"));
    const file = hubWith(stored(storedOf(piece.pcm, 12, piece)));
    live.run(6);
    file.run(6);
    const sums = { bass: [0, 0], mid: [0, 0], treble: [0, 0], energy: [0, 0], rms: [0, 0] };
    for (let i = 0; i < 240; i += 1) {
      const a = live.run(1 / 60);
      const b = file.run(1 / 60);
      for (const key of Object.keys(sums) as (keyof typeof sums)[]) {
        sums[key][0] += a[key] / 240;
        sums[key][1] += b[key] / 240;
      }
    }
    for (const [a, b] of Object.values(sums)) expect(Math.abs(a - b)).toBeLessThan(0.15);
  });

  it("shows a hit when it is heard, not before, and gives each once", () => {
    const { run, clock } = hubWith(stored(hits(6)));
    const seen: number[] = [];
    let early = 0;
    run(5.6, (frame) => {
      if (frame.beat) seen.push(clock.time);
      if (clock.time < 1.009) early = Math.max(early, frame.bassRaw, frame.rms);
      if (clock.time > 1.011 && clock.time < 1.05) expect(frame.rms).toBeGreaterThan(0.4);
    });
    expect(early).toBe(0);
    expect(seen).toHaveLength(10);
    seen.forEach((t, i) => expect(t - (1.01 + i / 2)).toBeLessThan(0.018));
  });

  it.each([0.5, 1, 1.75, 3])("is right at %f times the speed", (speed) => {
    const { run, clock } = hubWith(stored(hits(30)));
    clock.speed = speed;
    let beats = 0;
    const frame = run(20 / speed, (f) => {
      if (f.beat) beats += 1;
    });
    expect(clock.time).toBeCloseTo(20, 0);
    expect(Math.abs(beats - 38)).toBeLessThanOrEqual(1);
    expect(frame.beatPhase).toBeCloseTo(((clock.time - 1.01) * 2) % 1, 1);
  });

  it("shows the same after a seek as without, and no beat for the way in between", () => {
    const analysis = storedOf(MATERIAL.floor(20).pcm, 20, MATERIAL.floor(20));
    const straight = hubWith(stored(analysis));
    const jumped = hubWith(stored(analysis));
    const a = { ...straight.run(15) };
    jumped.run(1);
    jumped.clock.time = 14.9 - 1 / 60;
    let beats = 0;
    jumped.run(1 / 60, (f) => (beats += f.beat ? 1 : 0));
    expect(beats).toBe(0);
    const b = jumped.run(0.1);
    expect(jumped.clock.time).toBeCloseTo(straight.clock.time, 6);
    for (const key of ["bass", "mid", "treble", "energy", "rms", "lift", "beatPhase"] as const) expect(b[key]).toBeCloseTo(a[key], 4);
  });

  it("gives no beat twice when the clock steps back a little", () => {
    const { run, clock } = hubWith(stored(hits(6)));
    let beats = 0;
    const count = (f: AnalysisFrame) => (beats += f.beat ? 1 : 0);
    run(1.02, count);
    expect(beats).toBe(1);
    clock.time -= 0.03;
    run(0.1, count);
    expect(beats).toBe(1);
  });

  it("moves with the correction, in time of the room", () => {
    const { run, clock, hub } = hubWith(stored(hits(8)));
    hub.setOffset(200);
    clock.speed = 2;
    const seen: number[] = [];
    run(3, (f) => {
      if (f.beat) seen.push(clock.time);
    });
    expect(seen[0] - 1.01).toBeCloseTo(0.4, 1);
  });

  it("ends where the analysis ends, and says so", () => {
    const { run, hub } = hubWith(stored(hits(3, { bpm: null, beats: [] })));
    expect(run(2).basis).toBe("stored");
    expect(hub.status().beatBasis).toBe("none");
    const frame = run(2.5);
    expect(frame.basis).toBe("none");
    expect(frame.rms).toBeLessThan(0.01);
    expect(hub.why().text).toContain("nothing to follow");
  });

  it("refuses another format or a newer version, and takes the server's own example", () => {
    const raw = { ...hits(3), bands: toBase64(hits(3).bands), levels: toBase64(hits(3).levels), balance: "", flux: "", centroid: "", loudness: "" };
    expect(parseStored(raw)).not.toBeNull();
    expect(parseStored({ ...raw, format: "sonara.visualizer.analysis" })).not.toBeNull();
    expect(parseStored({ ...raw, format: "something.else" })).toBeNull();
    expect(parseStored({ ...raw, version: 2 })).toBeNull();
    const levels = new Uint8Array(raw.onsets.length).fill(7);
    expect(parseStored({ ...raw, onset_levels: toBase64(levels) })!.onset_levels).toEqual(levels);
    expect(parseStored({ ...raw, onsets: [...raw.onsets].reverse(), onset_levels: toBase64(levels) })!.onset_levels).toBeUndefined();
  });

  it("leaves out onsets that are faint for the song", () => {
    const analysis = hits(4);
    analysis.onset_levels = Uint8Array.from(analysis.onsets, (_, i) => (i % 2 ? 20 : 250));
    const { run } = hubWith(stored(analysis));
    let onsets = 0;
    run(3.9, (f) => (onsets += f.onset ? 1 : 0));
    expect(onsets).toBe(3);
  });
});

/** A player elsewhere that sends `hz` frames a second over a way that takes `way(n)` milliseconds. */
function sender(options: { hz?: number; way?: (n: number) => number; skew?: number; bpm?: number } = {}) {
  const { hz = 30, way = () => 20, skew = 0, bpm = 120 } = options;
  let time = 5000;
  const source = createRemoteSource({ now: () => time });
  const clock = new ManualClock();
  const hub = new AnalysisHub({ clock, sources: [source] });
  hub.subscribe(ALL);
  const frame = createFrame(2048);
  const waiting: { due: number; message: FrameMessage<Uint8Array> }[] = [];
  const beats: number[] = [];
  let sent = 0;
  let nextAt = time;
  /** Steps of a millisecond; a picture every 16. */
  const run = (seconds: number, each?: (f: AnalysisFrame, position: number) => void) => {
    for (const end = time + seconds * 1000; time < end; ) {
      time += 1;
      clock.time += 0.001;
      if (time >= nextAt) {
        nextAt += 1000 / hz;
        sent += 1;
        const phase = (clock.time * bpm) / 60;
        Object.assign(frame, { seq: sent, position: clock.time, playing: true, basis: "measured", bass: 0.5 + 0.5 * Math.sin(clock.time * 4), beats: Math.floor(phase), beatPhase: phase % 1, bpm, bpmConfidence: 0.9 });
        const message = parseFrame({ ...toText(encodeFrame(frame, { levels: true, bands: true, beats: true })), at: time + skew })!;
        waiting.push({ due: time + way(sent), message });
      }
      for (const item of waiting.splice(0)) {
        if (item.due <= time) source.push(item.message);
        else waiting.push(item);
      }
      if (time % 16 === 0) {
        const heard = hub.frame(time);
        if (heard.beat) beats.push(clock.time);
        each?.(heard, clock.time);
      }
    }
  };
  return { source, hub, clock, run, beats, frame, now: () => time };
}

describe("frames from another device", () => {
  it.each([0, 3_600_000, -250])("glides evenly over an uneven way (clocks %i ms apart)", (skew) => {
    const s = sender({ skew, way: (n) => 15 + ((n * 7919) % 11) * 5 });
    s.run(3);
    let last = -1;
    let worst = 0;
    let lag = 0;
    s.run(4, (f, position) => {
      if (last >= 0) worst = Math.max(worst, Math.abs(f.bass - last));
      last = f.bass;
      // How far behind is the curve, where it rises?
      for (let d = 0; d < 0.4; d += 0.002)
        if (Math.abs(0.5 + 0.5 * Math.sin((position - d) * 4) - f.bass) < 0.01) {
          lag = Math.max(lag, Math.cos(position * 4) > 0.7 ? d : 0);
          break;
        }
    });
    // The fastest the curve moves in 16 ms is 0.032.
    expect(worst).toBeLessThan(0.05);
    expect(lag).toBeLessThan(0.18);
  });

  it("gives beats when they are heard here, not when the message comes", () => {
    const s = sender({ way: (n) => 60 + (n % 5) * 10 });
    s.run(8);
    const late = s.beats.filter((t) => t > 2);
    expect(late.length).toBeGreaterThanOrEqual(11);
    expect(late.length).toBeLessThanOrEqual(12);
    for (const t of late) expect(Math.min((t * 2) % 1, 1 - ((t * 2) % 1))).toBeLessThan(0.07);
  });

  it("drops what is old, takes a player that starts again, and stops when nothing comes", () => {
    const s = sender();
    s.run(1);
    const loud = { ...s.frame, bass: 1 };
    const old = { ...encodeFrame({ ...loud, seq: 3 }, { levels: true }), at: s.now() - 900 };
    s.source.push(old);
    s.run(0.2);
    expect(s.hub.frame(s.now()).bass).toBeLessThan(0.99);
    // The page over there was opened again: it counts from 1.
    s.source.push({ ...encodeFrame({ ...loud, seq: 1, position: s.clock.time }, { levels: true }), at: s.now() + 1 });
    expect(s.hub.frame(s.now() + 20).bass).toBe(1);

    const quiet = sender({ hz: 30 });
    quiet.run(1);
    expect(quiet.hub.status().source).toBe("remote");
    quiet.source.end("gone");
    expect(quiet.hub.status().source).toBeNull();
  });

  it("lets the stored analysis take over while nothing arrives", () => {
    let now = 1000;
    const remote = createRemoteSource({ now: () => now });
    const clock = new ManualClock();
    const hub = new AnalysisHub({ clock, sources: [remote, stored(hits(60))] });
    hub.subscribe(ALL);
    const step = (seconds: number, send: boolean) => {
      for (let i = 0; i < seconds * 60; i += 1) {
        now += 1000 / 60;
        clock.time += 1 / 60;
        if (send && i % 3 === 0) remote.push({ type: "frame", n: Math.round(now), p: clock.time, playing: true, basis: "measured", lv: new Uint8Array(12).fill(90) });
        hub.frame(now);
      }
      return hub.frame(now).basis;
    };
    expect(step(1, true)).toBe("measured");
    expect(step(2.5, false)).toBe("stored");
    expect(step(0.5, true)).toBe("measured");
  });

  it("moves the position on with the speed between two states", () => {
    let now = 0;
    const clock = createFollowClock(() => now);
    expect(clock.position()).toBeNull();
    clock.set({ position: 10, duration: 20, playing: true, rate: 1.5, trackId: "a", at: 0 });
    now = 2000;
    expect(clock.position()).toBe(13);
    now = 60_000;
    expect(clock.position()).toBe(20);
    clock.set({ position: 4, duration: 20, playing: false, rate: 1, trackId: "a", at: 60_000 });
    now = 61_000;
    expect(clock.position()).toBe(4);
  });
});

describe("why it isn't the sound itself", () => {
  const notReady = (code: "ios" | "not_started" | "no_web_audio"): AnalysisSource => ({ ...createPcmSource(silence(), "measured", "live"), state: () => ({ ready: false, reason: "…", code }) });

  it("says what the picture follows and why", () => {
    const live = hubWith(createPcmSource(sine(300), "measured", "live"), stored(hits(60)));
    live.run(1);
    expect(live.hub.why()).toMatchObject({ source: "live", basis: "measured", code: null, because: null });
    for (const code of ["ios", "not_started", "no_web_audio"] as const) {
      const h = hubWith(notReady(code), stored(hits(60)));
      h.run(0.1);
      expect(h.hub.why()).toMatchObject({ source: "stored", basis: "stored", code });
      expect(h.hub.status()).toMatchObject({ code, reason: h.hub.why().because });
    }
    const none = hubWith(notReady("ios"));
    none.run(0.1);
    expect(none.hub.why()).toMatchObject({ source: null, basis: "none", code: "ios" });
    expect(none.hub.why().text).toContain("moves on its own");
  });

  it("notices when the same song goes on elsewhere, and comes back", () => {
    const h = hubWith(createPcmSource(sine(300), "measured", "live"), stored(hits(60)));
    const told: (string | null)[] = [];
    h.hub.onStatus((s) => told.push(s.code));
    h.run(1);
    let place: "embed" | "device" | null = "device";
    Object.assign(h.clock, { elsewhere: () => place });
    expect(h.run(0.2).basis).toBe("stored");
    expect(h.hub.why()).toMatchObject({ code: "device", because: "The song plays on another device." });
    place = "embed";
    h.clock.track = "next";
    h.run(0.1);
    expect(h.hub.why()).toMatchObject({ code: "embed", basis: "none" });
    place = null;
    h.clock.track = "track";
    expect(h.run(0.2).basis).toBe("measured");
    expect(told.at(-1)).toBeNull();
  });

  it("names silence that shouldn't be there, also over a seek, and finds back to the sound", () => {
    let level = 0;
    const h = hubWith(createPcmSource(pcmOf((t) => level * Math.sin(t * 900)), "measured", "live"), stored(hits(200)));
    expect(h.run(3).basis).toBe("stored");
    expect(h.hub.why().because).toContain("CORS");
    h.clock.time = 100;
    expect(h.run(0.5).basis).toBe("stored");
    level = 0.4;
    expect(h.run(1).basis).toBe("measured");
    expect(h.hub.why().code).toBeNull();
  });

  it("has one plain sentence for each case", () => {
    for (const code of ["embed", "device", "elsewhere", "ios", "no_web_audio", "not_started", "silent"] as const) {
      const { because } = explain("stored", "stored", code);
      expect(because).toMatch(/^[A-Z].*\.$/);
      expect(because!.split(". ")).toHaveLength(1);
    }
    expect(explain("remote", "stored", "device").text).toContain("stored analysis");
  });
});
