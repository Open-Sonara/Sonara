import { describe, expect, it } from "vitest";
import { barHeight, barsForWidth, coveredPart, downsample, isPlayed, overWholeSong, waveformEnabled } from "./waveform";

describe("waveform seek bar", () => {
  it("is on unless switched off in the preferences", () => {
    expect(waveformEnabled({})).toBe(true);
    expect(waveformEnabled(null)).toBe(true);
    expect(waveformEnabled({ waveform_seek: true })).toBe(true);
    expect(waveformEnabled({ waveform_seek: false })).toBe(false);
  });

  it("fits the bars to the width (3 px bar, 1 px gap), between 24 and what the server sends", () => {
    expect(barsForWidth(640)).toBe(160);
    expect(barsForWidth(400)).toBe(100);
    expect(barsForWidth(40)).toBe(24);
    expect(barsForWidth(0)).toBe(80);
    expect(barsForWidth(1000, 160)).toBe(160);
  });

  it("downsamples by keeping the loudest bar of each group", () => {
    expect(downsample([0, 10, 20, 30, 40, 50], 3)).toEqual([10, 30, 50]);
    expect(downsample([5, 255, 0, 1], 2)).toEqual([255, 1]);
    expect(downsample([1, 2, 3], 10)).toEqual([1, 2, 3]);
    expect(downsample([300, -4, Number.NaN], 3)).toEqual([255, 0, 0]);
    expect(downsample([], 10)).toEqual([]);
    expect(downsample(Array.from({ length: 160 }, (_, i) => i), 40)).toHaveLength(40);
  });

  it("says how much of a long song the bars show", () => {
    expect(coveredPart({ duration_ms: 3_600_000, covers_ms: 900_000 })).toBe(0.25);
    expect(coveredPart({ duration_ms: 200_000, covers_ms: 200_000 })).toBe(1);
    expect(coveredPart({ duration_ms: 200_000 })).toBe(1); // an answer the browser kept from before 1.16
    expect(coveredPart({ duration_ms: null, covers_ms: null })).toBe(1);
    expect(coveredPart({ duration_ms: 200_000, covers_ms: 0 })).toBe(1);
    expect(coveredPart(undefined)).toBe(1);
  });

  it("spreads the bars of a beginning over the whole song for modules", () => {
    expect(overWholeSong([10, 20, 30, 40, 50, 60, 70, 80], 0.25)).toEqual([40, 80, 0, 0, 0, 0, 0, 0]);
    expect(overWholeSong([10, 20], 1)).toEqual([10, 20]);
    expect(overWholeSong([10, 20], 0.001)).toEqual([20, 0]);
    expect(overWholeSong([], 0.5)).toEqual([]);
  });

  it("draws silence as a thin line and marks the played bars", () => {
    expect(barHeight(0, 28)).toBe(2);
    expect(barHeight(255, 28)).toBe(28);
    expect(barHeight(128, 28)).toBeCloseTo(14.05, 1);
    expect(isPlayed(0, 4, 30, 100)).toBe(true);
    expect(isPlayed(1, 4, 30, 100)).toBe(false);
    expect(isPlayed(3, 4, 100, 100)).toBe(true);
    expect(isPlayed(0, 4, 10, 0)).toBe(false);
  });
});
