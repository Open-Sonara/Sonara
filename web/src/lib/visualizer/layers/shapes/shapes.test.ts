import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";
import { CATALOG } from "../../scene/catalog";
import { linksOf } from "../../scene/links";
import { normalize } from "../../scene/normalize";
import type { Backend } from "../../scene/types";
import { COPY, Copies, defaultArrangement, KINDS, MOST, outlineRadii, outlineRadius, REPEATS, RIPPLES, type Arrangement } from "./layout";

const arrangement = (over: Partial<Arrangement> = {}): Arrangement => ({ ...defaultArrangement(), ...over });
const TAU = Math.PI * 2;

describe("outlines", () => {
  it("have their corners where they should", () => {
    for (const n of [3, 5, 6, 12]) {
      expect(outlineRadius(1, n, 0.5, 0)).toBeCloseTo(1, 6);
      // Halfway between two corners of a polygon: on its side.
      expect(outlineRadius(1, n, 0.5, Math.PI / n)).toBeCloseTo(Math.cos(Math.PI / n), 6);
      expect(outlineRadius(2, n, 0.4, Math.PI / n)).toBeCloseTo(0.4, 6);
      expect(outlineRadius(3, n, 0.3, Math.PI / n)).toBeCloseTo(0.3, 6);
    }
    expect(outlineRadius(0, 6, 0.5, 1.234)).toBe(1);
    // A polygon's side is straight: the point halfway along it is the mean of its ends.
    const a = [0, 1].map((k) => (k * TAU) / 6);
    const ends = a.map((t) => [Math.sin(t), Math.cos(t)]);
    const half = TAU / 12;
    const r = outlineRadius(1, 6, 0.5, half);
    expect(Math.sin(half) * r).toBeCloseTo((ends[0][0] + ends[1][0]) / 2, 6);
  });

  it("are the same worked out one by one and all at once", () => {
    const out = new Float32Array(90);
    for (const kind of [0, 1, 2, 3])
      for (const sides of [3, 7]) {
        outlineRadii(kind, sides, 0.45, out, 90);
        for (let i = 0; i < 90; i += 7) expect(out[i]).toBeCloseTo(outlineRadius(kind, sides, 0.45, (i / 90) * TAU), 5);
      }
  });
});

describe("copies", () => {
  it("are laid out for every way of repeating, inside their bounds", () => {
    for (const repeat of REPEATS.keys()) {
      const copies = new Copies();
      copies.step(1, arrangement({ repeat }), 0.2, 0.3, 0.5, true);
      copies.step(0.5, arrangement({ repeat }), 0.2, 0.3, 0.5, false);
      const n = copies.layout(arrangement({ repeat, copies: 12 }));
      expect(n).toBeGreaterThan(0);
      expect(n).toBeLessThanOrEqual(MOST);
      expect(copies.data.subarray(0, n * COPY).every(Number.isFinite)).toBe(true);
    }
  });

  it("put a circle's copies on the circle and rings inside each other", () => {
    const copies = new Copies();
    const n = copies.layout(arrangement({ repeat: 1, copies: 8, radius: 0.6, x: 0.2 }));
    expect(n).toBe(8);
    for (let i = 0; i < n; i += 1) expect(Math.hypot(copies.data[i * COPY] - 0.2, copies.data[i * COPY + 1])).toBeCloseTo(0.6, 5);
    const rings = copies.layout(arrangement({ repeat: 3, copies: 5, size: 0.1, radius: 0.8 }));
    const sizes = Array.from({ length: rings }, (_, i) => copies.data[i * COPY + 2]);
    expect(sizes).toEqual([...sizes].sort((a, b) => a - b));
    expect(sizes[4]).toBeCloseTo(0.9, 5);
  });

  it("fill a picture with a grid, but never more than the most", () => {
    const copies = new Copies();
    const n = copies.layout(arrangement({ repeat: 2, copies: 48 }));
    expect(n).toBeLessThanOrEqual(MOST);
    const ys = Array.from({ length: n }, (_, i) => copies.data[i * COPY + 1]);
    expect(Math.min(...ys)).toBeLessThan(-0.9);
    expect(Math.max(...ys)).toBeGreaterThan(0.9);
  });

  it("start ripples on a timer and on beats, a fifth of a second apart at least, and let them go", () => {
    const copies = new Copies();
    const a = arrangement({ repeat: 4, every: 2, life: 1 });
    // Without beats: one every two seconds.
    for (let i = 0; i < 60 * 5; i += 1) copies.step(1 / 60, a, 0, 0, 0, false);
    expect(copies.layout(a)).toBeLessThanOrEqual(1);
    // A beat on every frame: no more than five a second, never more than RIPPLES alive.
    let most = 0;
    for (let i = 0; i < 60 * 3; i += 1) {
      copies.step(1 / 60, arrangement({ repeat: 4, every: 8, life: 8 }), 0, 0, 0, true);
      most = Math.max(most, copies.layout(arrangement({ repeat: 4, every: 8, life: 8 })));
    }
    expect(most).toBeLessThanOrEqual(Math.min(RIPPLES, 3 * 5 + 1));
    expect(most).toBeGreaterThan(10);
    // Beats ignored when switched off.
    const calm = new Copies();
    for (let i = 0; i < 60; i += 1) calm.step(1 / 60, arrangement({ repeat: 4, every: 8, onBeat: false }), 0, 0, 0, true);
    expect(calm.layout(arrangement({ repeat: 4 }))).toBeLessThanOrEqual(1);
  });

  it("fade a ripple in and out", () => {
    const copies = new Copies();
    const a = arrangement({ repeat: 4, every: 100, life: 2 });
    copies.step(1 / 60, a, 0, 0, 0, true);
    copies.layout(a);
    expect(copies.data[5]).toBeLessThan(0.5);
    for (let i = 0; i < 30; i += 1) copies.step(1 / 60, a, 0, 0, 0, false);
    copies.layout(a);
    expect(copies.data[5]).toBeGreaterThan(0.4);
    for (let i = 0; i < 120; i += 1) copies.step(1 / 60, a, 0, 0, 0, false);
    expect(copies.layout(a)).toBe(0);
  });
});

describe("the shapes layer", () => {
  it("offers its switches and keeps its values in bounds", () => {
    expect(linksOf("shapes", CATALOG).map((l) => l.id)).toEqual(["bass_size", "mid_morph", "treble_jitter"]);
    const { doc } = normalize({ format: "sonara.visualizer.preset", version: 1, meta: { name: "T" }, scene: { layers: [{ id: "s", type: "shapes", params: { sides: 99, shape: "blob", copies: -3, morph: 4 } }] } });
    expect(doc!.scene.layers[0].params).toMatchObject({ sides: 12, shape: "polygon", copies: 1, morph: 1 });
  });

  let canvases: FakeCanvases;
  let benches: StageBench[] = [];
  beforeEach(() => {
    canvases = fakeCanvases();
  });
  afterEach(() => {
    for (const b of benches) b.stage.dispose();
    benches = [];
    canvases.restore();
  });

  for (const backend of ["webgl2", "canvas2d"] as Backend[])
    it(`draws every shape and way of repeating 100 frames with ${backend} and leaves nothing behind`, async () => {
      const b = new StageBench({ backend, quality: "balanced" });
      benches.push(b);
      for (const [i, shape] of KINDS.entries()) {
        const repeat = REPEATS[i % REPEATS.length];
        const params = { shape, repeat, copies: 12, jitter: i % 2 ? 0.5 : 0, morph_to: i % 3 ? "star" : "none", morph: 0.5, fill: 0.5, spin: 30, wave: 0.5, mix: i % 2 ? "light" : "paint" };
        const result = await b.stage.show({ format: "sonara.visualizer.preset", version: 1, meta: { name: "T" }, scene: { layers: [{ id: "s", type: "shapes", params }] } });
        expect(result).toMatchObject({ shown: true, problems: [] });
        b.frames(17);
      }
      expect(b.stage.status.problems).toEqual([]);
      b.stage.dispose();
      for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
    });
});
