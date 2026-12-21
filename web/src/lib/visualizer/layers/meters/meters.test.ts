import { describe, expect, it } from "vitest";
import { createFrame } from "../../analysis/frame";
import { placeFaces } from "./face";
import { Ballistics, deflection, Levels, onScale, PeakHold, SCALES, SILENT_DB, SongLevel, toDb } from "./model";

describe("meters", () => {
  it("count decibels as audio meters do", () => {
    expect(toDb(1)).toBe(0);
    expect(toDb(0.5)).toBeCloseTo(-6.02, 2);
    expect(toDb(0)).toBe(SILENT_DB);
    // 0 VU stands at 71 % of the needle's way, +3 VU at the end.
    expect(deflection(0)).toBeCloseTo(0.708, 3);
    expect(deflection(3)).toBeCloseTo(1, 3);
    expect(deflection(-20)).toBeCloseTo(0.0708, 3);
    expect(deflection(SILENT_DB)).toBe(0);
  });

  it("move a needle like a VU meter: 99 % after 300 ms, then a little too far", () => {
    const needle = new Ballistics();
    let at300 = 0;
    let highest = 0;
    for (let t = 0; t < 1.5; t += 1 / 60) {
      needle.step(0.7, 1 / 60);
      if (Math.abs(t - 0.3) < 1 / 120) at300 = needle.value;
      highest = Math.max(highest, needle.value);
    }
    expect(at300 / 0.7).toBeGreaterThan(0.97);
    expect(at300 / 0.7).toBeLessThan(1.02);
    expect(highest / 0.7 - 1).toBeGreaterThan(0.005);
    expect(highest / 0.7 - 1).toBeLessThan(0.02);
    expect(needle.value).toBeCloseTo(0.7, 3);
  });

  it("move the same at any frame rate", () => {
    const fast = new Ballistics();
    const slow = new Ballistics();
    for (let i = 0; i < 144; i += 1) fast.step(1, 1 / 144);
    for (let i = 0; i < 24; i += 1) slow.step(1, 1 / 24);
    expect(fast.value).toBeCloseTo(slow.value, 2);
  });

  it("hold peaks and let them fall by so many decibels a second", () => {
    const peak = new PeakHold();
    peak.step(-3, 1 / 60, 12, 1);
    for (let i = 0; i < 54; i += 1) peak.step(-60, 1 / 60, 12, 1);
    expect(peak.value).toBeCloseTo(-13.8, 1);
    expect(peak.held).toBe(-3);
    for (let i = 0; i < 60; i += 1) peak.step(-60, 1 / 60, 12, 1);
    expect(peak.held).toBeLessThan(-3);
    expect(peak.held).toBeGreaterThanOrEqual(peak.value);
  });

  it("find the level a song comes back to", () => {
    const song = new SongLevel();
    for (let i = 0; i < 600; i += 1) song.step(i % 60 < 30 ? -9 : -30, 1 / 60);
    expect(song.value).toBeGreaterThan(-13);
    expect(song.value).toBeLessThan(-8);
    // Silence doesn't pull it down.
    for (let i = 0; i < 600; i += 1) song.step(SILENT_DB, 1 / 60);
    expect(song.value).toBeGreaterThan(-13);
  });

  it("read both sides from the sound, and from what a stored analysis knows", () => {
    const frame = createFrame(2048, true);
    frame.basis = "measured";
    frame.hasWaveform = true;
    for (let i = 0; i < frame.waveformL.length; i += 1) {
      frame.waveformL[i] = 0.5 * Math.sin(i * 0.05);
      frame.waveformR[i] = 0.25 * Math.sin(i * 0.05);
    }
    const levels = new Levels();
    for (let i = 0; i < 60; i += 1) levels.read(frame, 1 / 60);
    expect(levels.rms[0]).toBeCloseTo(0.5 / Math.SQRT2, 2);
    expect(levels.rms[1]).toBeCloseTo(0.25 / Math.SQRT2, 2);
    expect(levels.peak[0]).toBeCloseTo(0.5, 2);
    expect(levels.correlation).toBeCloseTo(1, 2);
    expect(levels.balance).toBeCloseTo(-1 / 3, 2);
    frame.waveformR.set(frame.waveformL.map((v) => -v));
    for (let i = 0; i < 120; i += 1) levels.read(frame, 1 / 60);
    expect(levels.correlation).toBeLessThan(-0.95);

    const stored = createFrame(2048);
    Object.assign(stored, { basis: "stored", hasWaveform: false, rms: 0.3, peak: 0.8, balance: 0.2, width: 0.1 });
    for (let i = 0; i < 120; i += 1) levels.read(stored, 1 / 60);
    expect(levels.rms[1]).toBeGreaterThan(levels.rms[0]);
    expect(levels.balance).toBeCloseTo(0.2, 1);
    expect(levels.correlation).toBeGreaterThan(0.8);
    expect(levels.rms[2]).toBeGreaterThan(0.25);

    stored.basis = "none";
    levels.read(stored, 1 / 60);
    expect([...levels.rms]).toEqual([0, 0, 0]);
  });

  it("have scales with their marks in order", () => {
    for (const scale of Object.values(SCALES)) {
      const places = scale.marks.map((m) => m.at);
      expect(places).toEqual([...places].sort((a, b) => a - b));
      expect(places[0]).toBeGreaterThanOrEqual(0);
      expect(places[places.length - 1]).toBeLessThanOrEqual(1);
    }
    expect(onScale(-6, SCALES.peaks)).toBeCloseTo(SCALES.peaks.zone, 5);
    expect(onScale(99, SCALES.bar)).toBe(1);
  });

  it("put instruments next to each other when there's room, else one above the other", () => {
    const wide = placeFaces(2, 1280, 720);
    expect(wide[0].y).toBe(wide[1].y);
    const tall = placeFaces(2, 360, 640);
    expect(tall[0].x).toBe(tall[1].x);
    for (const box of [...wide, ...tall]) {
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.width / box.height).toBeCloseTo(1.52, 2);
    }
  });
});
