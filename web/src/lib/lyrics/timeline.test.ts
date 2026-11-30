import { describe, expect, it } from "vitest";
import { clock, expectedWordMs, holdProgress, rulerTicks, tickStep, timeToX, viewEnd, viewStart, waveformPath, waveformSlice, xToTime, type TimelineView } from "./timeline";

const view: TimelineView = { center: 10_000, anchor: 0.3, width: 600, pxPerMs: 0.12 };

describe("timeline view", () => {
  it("puts the anchor time at 30% and maps times to pixels and back", () => {
    expect(viewStart(view)).toBe(8500); // 180 px before, at 0.12 px a ms
    expect(viewEnd(view)).toBe(13_500);
    expect(timeToX(10_000, view)).toBeCloseTo(180);
    expect(timeToX(8500, view)).toBeCloseTo(0);
    expect(xToTime(600, view)).toBeCloseTo(13_500);
    expect(xToTime(timeToX(11_234, view), view)).toBeCloseTo(11_234);
  });

  it("spaces ruler ticks so they stay readable, labelling whole seconds", () => {
    expect(tickStep(0.12)).toBe(500);
    expect(tickStep(0.24)).toBe(250);
    expect(tickStep(0.06)).toBe(1000);
    const ticks = rulerTicks(-700, 2100, 0.12);
    expect(ticks.map((t) => t.ms)).toEqual([0, 500, 1000, 1500, 2000]);
    expect(ticks.map((t) => t.label)).toEqual(["0:00", null, "0:01", null, "0:02"]);
    expect(clock(65_400)).toBe("1:05");
  });
});

describe("waveform", () => {
  it("reads the loudness under the window off the song's bars, smoothly", () => {
    const bars = [0, 100, 200, 100]; // four bars over 4 s: their middles are at 0.5, 1.5, 2.5 and 3.5 s
    expect(waveformSlice(bars, 4000, 500, 2500, 3)).toEqual([0, 100, 200]);
    expect(waveformSlice(bars, 4000, 1000, 1000, 1)).toEqual([50]); // halfway between the first two
    expect(waveformSlice(bars, 4000, -1000, 5000, 2)).toEqual([0, 0]); // outside the song
    expect(waveformSlice([], 4000, 0, 1000, 4)).toEqual([]);
  });

  it("draws a closed shape around the middle", () => {
    const path = waveformPath([0, 255, 0], 100, 40);
    expect(path.startsWith("M0.0,")).toBe(true);
    expect(path).toContain("L50.0,1.0"); // the loudest reaches the top
    expect(path.endsWith("Z")).toBe(true);
    expect(waveformPath([1], 100, 40)).toBe("");
  });
});

describe("the held word's fill", () => {
  it("grows towards how long the word takes to sing, faster when the song is slowed", () => {
    expect(expectedWordMs("a")).toBe(250);
    expect(expectedWordMs("ridge")).toBe(450);
    expect(expectedWordMs("supercalifragilistic")).toBe(1500);
    expect(holdProgress(0, "ridge")).toBe(0);
    expect(holdProgress(225, "ridge")).toBeCloseTo(0.5);
    expect(holdProgress(225, "ridge", 0.5)).toBeCloseTo(0.25); // at half speed the word takes twice as long
    expect(holdProgress(5000, "ridge")).toBe(1);
  });
});
