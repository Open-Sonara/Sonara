/** The layers of spectrum, waveform, spectrogram and meters: every way they can be set, on fake canvases, and cleaned up. */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createBandMap } from "../../analysis/features";
import { createFrame } from "../../analysis/frame";
import { AnalysisHub } from "../../analysis/hub";
import { ManualClock } from "../../analysis/testing";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";
import { normalize } from "../../scene/normalize";
import type { Backend } from "../../scene/types";
import { arrange } from "../spectrum/layout";
import { COLUMNS, History, marks } from "../spectrogram/history";
import { tunnelEnd } from "../spectrogram/painter-2d";
import { Trace } from "../waveform/model";
import { keepFor } from "./afterglow";
import { Boxes, Path, smoothAt, type Ground } from "./shapes";
import { drawBoxes, drawLine, heightStyle } from "./shapes-2d";

let canvases: FakeCanvases;
const benches: StageBench[] = [];

beforeEach(() => {
  canvases = fakeCanvases();
});
afterEach(() => {
  for (const bench of benches.splice(0)) bench.stage.dispose();
  canvases.restore();
});

const doc = (type: string, params: Record<string, unknown>) => ({ format: "sonara.visualizer.preset", version: 1, meta: { name: "Test" }, scene: { layers: [{ id: "a", type, params }] } });

const VARIANTS: Record<string, Record<string, unknown>[]> = {
  spectrum: [
    {},
    { style: "blocks", layout: "horizontal", stereo: "side", mirror: "middle", peaks: true, trails: 0.5 },
    { style: "line", layout: "circle", stereo: "opposite", fill: 1, glow: 1, reflection: 0.5 },
    { style: "area", base: "center", stereo: "mirror", color_by: "height", fade: 0.8, scale: "bark", bars: 256, blend: 1 },
    { style: "bars", base: "top", color_by: "level", ranges: true, r2_gain: 2, scale: "linear", bars: 8, reflection: 0.8 },
  ],
  waveform: [
    {},
    { layout: "circle", style: "filled", stereo: "lanes", spin: 10 },
    { style: "mirrored", stereo: "overlay", afterglow: 0.7, grid: 1 },
    { style: "dots", dots: 256, color_by: "height" },
    { layout: "xy", beam: true, afterglow: 0.5, grid: 0.5, upright: false },
  ],
  spectrogram: [{}, { layout: "down", labels: true, scale: "bark" }, { layout: "ring", rows: 32, seconds: 2 }, { layout: "tunnel", clear: false, rows: 512, seconds: 60 }],
  meters: [
    {},
    { channels: "mix", auto: true, labels: false },
    { kind: "bar", upright: true, blocks: 0 },
    { kind: "peaks", hold: 0 },
    { kind: "loudness" },
    { kind: "correlation", blocks: 120 },
    { kind: "balance", upright: true },
  ],
};

describe("the layers of spectrum, waveform, spectrogram and meters", () => {
  it("keep every value they are given within their limits", () => {
    for (const type of Object.keys(VARIANTS)) {
      const wild = normalize(doc(type, { bars: 9999, seconds: -4, kind: "laser", rows: 1.5, reference: Number.NaN, thickness: "thick", range: { from: 20_000, to: 10 } }));
      expect(wild.doc).toBeDefined();
      const params = wild.doc!.scene.layers[0].params;
      for (const value of Object.values(params)) if (typeof value === "number") expect(Number.isFinite(value)).toBe(true);
      if (type === "meters") expect(params.kind).toBe("needle");
      for (const variant of VARIANTS[type]) expect(normalize(doc(type, variant)).notes).toEqual([]);
    }
  });

  for (const backend of ["webgl2", "canvas2d"] as Backend[])
    for (const [type, variants] of Object.entries(VARIANTS))
      it(`${type} runs 100 frames each way with ${backend}, with and without analysis, and leaves nothing behind`, async () => {
        for (const nothing of [false, true]) {
          const clock = new ManualClock();
          const bench = new StageBench({ backend, quality: "high", ...(nothing ? { hub: new AnalysisHub({ clock, sources: [] }) } : {}) });
          benches.push(bench);
          for (const variant of variants) {
            const result = await bench.stage.show(doc(type, variant), { transition: { type: "cut", duration: 0 } });
            expect(result).toMatchObject({ shown: true, problems: [] });
            bench.frames(100);
            expect(bench.stage.status).toMatchObject({ state: "running", backend, problems: [] });
          }
          bench.resize(300, 900);
          bench.frames(5);
          bench.stage.dispose();
        }
        for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
      });
});

describe("spectrum", () => {
  it("puts bars in order: mirrored, side by side, back to back", () => {
    expect([...arrange(3, "none", "mix").index]).toEqual([0, 1, 2]);
    expect([...arrange(3, "middle", "mix").index]).toEqual([2, 1, 0, 0, 1, 2]);
    expect([...arrange(2, "edges", "side").index]).toEqual([0, 1, 3, 2]);
    expect([...arrange(2, "none", "mirror").index]).toEqual([1, 0, 2, 3]);
    const back = arrange(2, "none", "opposite");
    expect([...back.index]).toEqual([0, 1]);
    expect([...back.other!]).toEqual([2, 3]);
  });

  it("divides frequencies as the ear does on the bark scale", () => {
    const bark = createBandMap(24, 2048, 48_000, { from: 30, to: 16_000, scale: "bark" });
    const log = createBandMap(24, 2048, 48_000, { from: 30, to: 16_000, scale: "log" });
    // The ear's bands are wide at the bottom: fewer bars for the bass than by octave.
    const below = (centers: Float32Array) => centers.filter((hz) => hz < 200).length;
    expect(below(bark.centers)).toBeLessThan(below(log.centers));
    for (let i = 1; i < 24; i += 1) expect(bark.centers[i]).toBeGreaterThan(bark.centers[i - 1]);
  });

  it("reads between values without dipping below nothing, around a circle too", () => {
    const values = Float32Array.from([0, 1, 0, 0]);
    expect(smoothAt(values, 4, 1)).toBeCloseTo(1, 5);
    expect(smoothAt(values, 4, 0.5)).toBeGreaterThan(0.4);
    expect(smoothAt(values, 4, 2.5)).toBeGreaterThanOrEqual(0);
    expect(smoothAt(values, 4, 3.5, true)).toBeCloseTo(smoothAt(Float32Array.from([0, 0, 0, 1]), 4, 1.5), 5);
    expect(smoothAt(values, 4, 0.5, true)).toBeCloseTo(smoothAt(Float32Array.from([0, 0, 1, 0]), 4, 1.5), 5);
  });
});

describe("waveform", () => {
  it("stands still on a repeating wave and draws a calm line without one", () => {
    const frame = createFrame(2048);
    Object.assign(frame, { basis: "measured", hasWaveform: true, peak: 0.5 });
    const trace = new Trace();
    const settings = { span: 20, trigger: true, auto: false, smooth: 0, stereo: false, time: 0 };
    const firsts: number[] = [];
    for (let k = 0; k < 6; k += 1) {
      for (let i = 0; i < frame.waveform.length; i += 1) frame.waveform[i] = 0.5 * Math.sin(((i + k * 137) * 2 * Math.PI * 220) / 48_000);
      trace.step(frame, 1 / 60, settings);
      firsts.push(trace.left[0]);
    }
    expect(Math.max(...firsts) - Math.min(...firsts)).toBeLessThan(0.05);
    frame.basis = "none";
    for (let i = 0; i < 120; i += 1) trace.step(frame, 1 / 60, { ...settings, time: i / 60 });
    expect(trace.real).toBe(0);
    const line = [...trace.left.subarray(0, trace.count)];
    expect(Math.max(...line)).toBeLessThan(0.5);
    expect(Math.max(...line) - Math.min(...line)).toBeGreaterThan(0);
  });

  it("keeps an afterglow for longer the more there is of it", () => {
    expect(keepFor(0, 1 / 60)).toBe(0);
    expect(keepFor(0.5, 1 / 60)).toBeLessThan(keepFor(1, 1 / 60));
    expect(keepFor(1, 0)).toBe(1);
  });
});

describe("spectrogram", () => {
  it("fills a column per moment and says which frequencies are where", () => {
    const frame = createFrame(2048);
    Object.assign(frame, { basis: "measured", hasSpectrum: true });
    frame.spectrum.fill(0.9);
    const history = new History();
    const settings = { seconds: 2, rows: 64, range: { from: 40, to: 14_000 }, scale: "log" as const, tilt: 0, sensitivity: 0, floor: 0.3 };
    expect(history.prepare(frame, settings)).toBe(true);
    expect(history.prepare(frame, settings)).toBe(false);
    const written = new Set<number>();
    for (let i = 0; i < 120; i += 1) history.step(frame, 1 / 60, settings, (column, data) => (written.add(column), expect(data.length).toBe(64)));
    expect(written.size).toBeGreaterThan(100);
    expect(Math.max(...written)).toBeLessThan(COLUMNS);
    expect(history.newest[10]).toBeGreaterThan(200);
    const found = marks(history.centers);
    expect(found.map((m) => m.hz)).toContain(1000);
    for (const { at } of found) expect(at).toBeGreaterThanOrEqual(0);
    expect(tunnelEnd(16 / 9)).toBeCloseTo(tunnelEnd(9 / 16), 5);
  });
});

/** A canvas that writes down what it is asked to do. */
function recorder(): { ctx: CanvasRenderingContext2D; calls: [string, unknown[]][] } {
  const calls: [string, unknown[]][] = [];
  const values: Record<string, unknown> = { createLinearGradient: () => ({ addColorStop: () => undefined }), createRadialGradient: () => ({ addColorStop: () => undefined }) };
  const ctx = new Proxy(values, {
    get: (target, key) => (key in target ? target[key as string] : (...args: unknown[]) => void calls.push([String(key), args])),
    set: (target, key, value) => ((target[key as string] = value), true),
  }) as unknown as CanvasRenderingContext2D;
  return { ctx, calls };
}

describe("drawing on a 2D canvas", () => {
  const colors = { version: 1, css: (t: number) => `rgb(${Math.round(t * 255)},0,0)` };

  it("places bars, upright and turned, in whole quarter pixels", () => {
    const { ctx, calls } = recorder();
    const boxes = new Boxes(8);
    boxes.add(10.3, 100.1, 0, -1, 3.37, 0, 40.71, 0, 0.5, 1);
    boxes.add(20.3, 100.1, 0, -1, 3.37, 0, 40.71, 2.2, 0.5, 0.8);
    boxes.add(200.5, 200.5, Math.cos(0.7), Math.sin(0.7), 2.13, 30.2, 61.9, 0, 0.2, 1);
    boxes.add(200.5, 200.5, Math.cos(2.1), Math.sin(2.1), 2.13, 30.2, 61.9, 1.4, 0.2, 1);
    drawBoxes(ctx, boxes, colors, "#fff", null);
    const placed = calls.filter(([name]) => /^(fillRect|rect|roundRect|moveTo|lineTo|arcTo)$/.test(name));
    expect(placed.length).toBeGreaterThan(8);
    for (const [, args] of placed) for (const value of args.flat()) expect(Number.isInteger(value)).toBe(true);
    // Everything in quarter pixels is drawn with the scale of a quarter, and the scale is put back.
    expect(calls.filter(([name]) => name === "save").length).toBe(calls.filter(([name]) => name === "restore").length);
  });

  it("keeps the gradient along the height until the ground or the colors change", () => {
    const { ctx } = recorder();
    const ground: Ground = { kind: "x", foot: 300, way: -1, cx: 0, cy: 0, radius: 0, full: 200 };
    const first = heightStyle(ctx, ground, colors);
    expect(heightStyle(ctx, ground, colors)).toBe(first);
    const changed = heightStyle(ctx, { ...ground, full: 210 }, colors);
    expect(changed).not.toBe(first);
    expect(heightStyle(ctx, { ...ground, full: 210 }, { ...colors, version: 2 })).not.toBe(changed);
    // Colors without a version can't be known to stay the same.
    const plain = { css: colors.css };
    expect(heightStyle(ctx, ground, plain)).not.toBe(heightStyle(ctx, ground, plain));
  });

  it("draws the glow of a long line with fewer points than the line", () => {
    const { ctx, calls } = recorder();
    const path = new Path(1024);
    for (let i = 0; i < 1000; i += 1) path.add(i, 100 + Math.sin(i / 9) * 40, 0.5);
    drawLine(ctx, path, { width: 2, glow: 0.8, reach: 12, byHeight: false, alpha: 1, accent: false }, "#fff");
    const starts = calls.map(([name], i) => (name === "moveTo" ? i : -1)).filter((i) => i >= 0);
    expect(starts).toHaveLength(2);
    const glowPoints = starts[1] - starts[0];
    expect(glowPoints).toBeLessThan(300);
    expect(calls.slice(starts[1]).filter(([name]) => name === "lineTo")).toHaveLength(999);
    expect(calls.filter(([name]) => name === "stroke")).toHaveLength(4);
  });
});
