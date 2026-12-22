import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalysisHub } from "@/lib/visualizer/analysis/hub";
import { createDemoSource } from "@/lib/visualizer/analysis/sources/demo";
import type { FrameSource } from "@/lib/visualizer/analysis/sources/types";
import { ManualClock } from "@/lib/visualizer/analysis/testing";
import type { Ticking } from "@/lib/visualizer/render/ticker";
import { startAnalysisFeed, WAVEFORM_POINTS, type AnalysisMessage } from "./analysis-feed";

/** Finished numbers, as a source that hears a song gives them. */
function source(over: Partial<FrameSource> = {}) {
  const state = { ready: true, reason: null as string | null, open: 0 };
  const made: FrameSource = {
    id: "remote",
    kind: "frame",
    basis: "measured",
    beatBasis: "estimated",
    state: () => ({ ready: state.ready, reason: state.reason }),
    open: () => void (state.open += 1),
    close: () => void (state.open = 0),
    read(frame) {
      frame.bands.fill(0.5);
      frame.waveform.forEach((_, i) => (frame.waveform[i] = i / frame.waveform.length));
      if (frame.waveformL !== frame.waveform) {
        frame.waveformL.fill(0.25);
        frame.waveformR.fill(-0.25);
      }
      frame.hasWaveform = frame.hasStereo = true;
      frame.bass = 0.8;
      frame.rms = 0.4;
      frame.balance = 0.1;
      frame.bpm = 128;
      frame.beat = true;
      return true;
    },
    ...over,
  };
  return { made, state };
}

function setup(made: FrameSource | null, waveform = true) {
  const clock = new ManualClock();
  const hub = new AnalysisHub({ clock, sources: made ? [made] : [] });
  let target: Ticking | null = null;
  let awake = true;
  const wake = vi.fn(() => {
    awake = true;
    return true;
  });
  const remove = vi.fn(() => {
    target = null;
  });
  const sent: { message: AnalysisMessage; transfer: Transferable[] }[] = [];
  let now = 1000;
  const feed = startAnalysisFeed((message, transfer) => sent.push({ message, transfer }), {
    hub: () => Promise.resolve(hub),
    ticker: () => Promise.resolve({ add: (added: Ticking) => ((target = added), { wake, remove }) }),
    waveform: () => Promise.resolve(waveform),
  });
  const run = (frames: number) => {
    for (let i = 0; i < frames; i += 1) {
      now += 1000 / 60;
      if (clock.isPlaying) clock.time += 1 / 60;
      if (target && awake) awake = target.tick(now, false);
    }
  };
  return { clock, hub, feed, sent, run, wake, remove, target: () => target, awake: () => awake };
}

afterEach(() => vi.restoreAllMocks());

describe("what a component with audio.analysis gets", () => {
  it("one message per analysed frame, with where the numbers come from and arrays to hand over", async () => {
    const { made } = source();
    const t = setup(made);
    await Promise.resolve();
    await Promise.resolve();
    expect(t.target()?.maxFps).toBe(60);
    t.run(20);
    expect(t.sent.length).toBe(20);
    const { message, transfer } = t.sent.at(-1)!;
    expect(message).toMatchObject({ type: "analysis", track_id: "track", playing: true, basis: "measured", beat_basis: "estimated", reason: null });
    expect(message.bands).toHaveLength(32);
    expect(message.bands![0]).toBeCloseTo(0.5);
    for (const list of [message.waveform, message.left, message.right]) expect(list).toHaveLength(WAVEFORM_POINTS);
    expect(message.waveform![256]).toBeCloseTo(0.5, 2); // the whole window, thinned out
    expect(message.left![0]).toBeCloseTo(0.25);
    expect(message.right![0]).toBeCloseTo(-0.25);
    expect(message.levels).toMatchObject({ bass: 0.8 });
    expect(message.levels!.balance).toBeCloseTo(0.1);
    expect(message.beat).toMatchObject({ bpm: 128 });
    expect(message.beat!.count).toBeGreaterThan(1);
    expect(message.position_ms).toBeCloseTo((20 / 60) * 1000, -1);
    expect(transfer).toEqual([message.bands!.buffer, message.waveform!.buffer, message.left!.buffer, message.right!.buffer]);
    // Its own copies: the shared frame's arrays must survive being handed over.
    expect(transfer).not.toContain(t.hub.frame(0).bands.buffer);
  });

  it("leaves out the waveform unless the person lets apps have it", async () => {
    const { made } = source();
    const t = setup(made, false);
    await Promise.resolve();
    await Promise.resolve();
    t.run(5);
    const { message, transfer } = t.sent.at(-1)!;
    expect(message).toMatchObject({ basis: "measured", waveform: null, left: null, right: null });
    expect(message.bands).toHaveLength(32);
    expect(transfer).toEqual([message.bands!.buffer]);
  });

  it("falls to zero after a pause, then lets go of the analysis until something plays again", async () => {
    const { made, state } = source();
    const t = setup(made);
    await Promise.resolve();
    await Promise.resolve();
    t.run(20);
    expect(state.open).toBeGreaterThan(0);
    t.clock.isPlaying = false;
    const before = t.sent.length;
    t.run(120);
    const falling = t.sent.slice(before).map((s) => s.message);
    expect(falling.length).toBeGreaterThan(20);
    expect(falling.length).toBeLessThan(45); // 0.6 seconds
    expect(falling.every((m) => m.playing === false)).toBe(true);
    expect(falling.at(-1)!.levels!.bass).toBe(0);
    expect(falling.at(-1)!.bands!.every((v) => v === 0)).toBe(true);
    expect(t.awake()).toBe(false);
    expect(state.open).toBe(0);

    t.clock.isPlaying = true;
    t.feed.wake();
    t.run(10);
    expect(t.sent.at(-1)!.message).toMatchObject({ playing: true, basis: "measured" });
    expect(state.open).toBeGreaterThan(0);
  });

  it("says once why there's nothing, and never makes numbers up", async () => {
    const { made, state } = source();
    state.ready = false;
    const t = setup(made);
    t.clock.heard = false; // another device plays
    await Promise.resolve();
    await Promise.resolve();
    t.run(20);
    expect(t.sent).toHaveLength(0); // a source may still be connecting
    t.run(120);
    expect(t.sent).toHaveLength(1);
    const { message, transfer } = t.sent[0];
    expect(message.basis).toBe("none");
    expect(message.reason).toMatch(/can’t be analysed here/);
    expect([message.bands, message.waveform, message.left, message.right, message.levels, message.beat, message.seq]).toEqual(Array(7).fill(null));
    expect(transfer).toEqual([]);
    // Heard again, gone again: said again.
    t.clock.heard = true;
    state.ready = true;
    t.hub.addSource(source().made);
    t.run(5);
    expect(t.sent.at(-1)!.message.basis).toBe("measured");
  });

  it("doesn't pass a sample signal off as the music", async () => {
    const t = setup(null);
    t.hub.addSource(createDemoSource());
    t.hub.force("demo");
    await Promise.resolve();
    await Promise.resolve();
    t.run(60);
    expect(t.sent).toHaveLength(1);
    expect(t.sent[0].message).toMatchObject({ basis: "none", bands: null, reason: "A sample signal is on show, not your music." });
  });

  it("marks a stored analysis, which has no waveform, as stored", async () => {
    const { made } = source({
      id: "stored",
      basis: "stored",
      beatBasis: "stored",
      read(frame) {
        frame.bands.fill(0.2);
        frame.hasWaveform = frame.hasStereo = false;
        return true;
      },
    });
    const t = setup(made);
    await Promise.resolve();
    await Promise.resolve();
    t.run(5);
    const { message, transfer } = t.sent.at(-1)!;
    expect(message).toMatchObject({ basis: "stored", beat_basis: "stored", waveform: null, left: null, right: null });
    expect(message.levels).toMatchObject({ balance: null, width: null });
    expect(transfer).toHaveLength(1);
  });

  it("stops for good, also while the analysis is still loading", async () => {
    const { made, state } = source();
    const t = setup(made);
    t.feed.stop();
    await Promise.resolve();
    await Promise.resolve();
    expect(t.target()).toBeNull();
    const u = setup(made);
    await Promise.resolve();
    await Promise.resolve();
    u.run(5);
    u.feed.stop();
    expect(u.remove).toHaveBeenCalled();
    expect(state.open).toBe(0);
  });

  it("says when the analysis couldn't be loaded", async () => {
    const sent: AnalysisMessage[] = [];
    startAnalysisFeed((message) => sent.push(message), { hub: () => Promise.reject(new Error("offline")), ticker: () => Promise.reject(new Error("offline")) });
    await new Promise((done) => setTimeout(done, 0));
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ basis: "none", bands: null });
    expect(sent[0].reason).toContain("couldn’t be loaded");
  });
});
