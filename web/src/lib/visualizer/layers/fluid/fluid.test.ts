import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { PROFILE_LIST, qualityOf } from "../../render/quality";
import { SceneRun } from "../../render/run";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";
import { CATALOG } from "../../scene/catalog";
import { normalize } from "../../scene/normalize";
import { fluidSize, gridOf, stream } from "./layer";

const preset = (params: Record<string, unknown> = {}, fallback = false) => ({
  format: "sonara.visualizer.preset",
  version: 1,
  meta: { name: "T" },
  scene: { layers: [{ id: "ink", type: "fluid", params }] },
  ...(fallback ? { fallback: { layers: [{ id: "g", type: "gradient" }] } } : {}),
});

describe("the fluid's size", () => {
  it("grows with the quality and stays within bounds", () => {
    const sizes = PROFILE_LIST.filter((p) => p.id !== "off" && p.id !== "custom").map((p) => fluidSize(qualityOf(p.id), false));
    for (let i = 1; i < sizes.length; i += 1) {
      expect(sizes[i].sim).toBeGreaterThanOrEqual(sizes[i - 1].sim);
      expect(sizes[i].iterations).toBeGreaterThanOrEqual(sizes[i - 1].iterations);
    }
    for (const s of sizes) {
      expect(s.sim).toBeGreaterThanOrEqual(96);
      expect(s.sim).toBeLessThanOrEqual(384);
      expect(s.dye).toBeGreaterThanOrEqual(s.sim);
      expect(s.iterations).toBeLessThanOrEqual(40);
    }
    // Where the processor draws WebGL: as small as it gets.
    expect(fluidSize(qualityOf("ultra"), true).sim).toBeLessThan(sizes[0].sim);
    expect(gridOf(256, 16 / 9)).toEqual([256, 144]);
    expect(gridOf(256, 0.5)).toEqual([128, 256]);
    expect(gridOf(256, Number.NaN).every(Number.isFinite)).toBe(true);
  });

  it("keeps its streams in the picture, pushing one way each", () => {
    const out = new Float32Array(4);
    for (const n of [1, 3, 6])
      for (let i = 0; i < n; i += 1)
        for (const time of [0, 7.5, 300]) {
          stream(i, n, time, 16 / 9, out);
          expect(Math.abs(out[0])).toBeLessThan(16 / 9);
          expect(Math.abs(out[1])).toBeLessThan(1);
          expect(Math.hypot(out[2], out[3])).toBeCloseTo(1, 5);
        }
  });
});

describe("where WebGL is drawn by the processor", () => {
  it("presets with a fallback draw that instead of a layer too heavy for it", () => {
    const { doc } = normalize(preset({}, true));
    expect(SceneRun.sceneFor(doc!, "webgl2", CATALOG, false)).toBe(doc!.scene);
    expect(SceneRun.sceneFor(doc!, "webgl2", CATALOG, true)).toBe(doc!.fallback);
    expect(SceneRun.sceneFor(doc!, "canvas2d", CATALOG)).toBe(doc!.fallback);
    // Without a fallback the layer does what it can.
    const { doc: alone } = normalize(preset());
    expect(SceneRun.sceneFor(alone!, "webgl2", CATALOG, true)).toBe(alone!.scene);
  });
});

describe("on a stage", () => {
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

  it("runs 100 frames, follows another size and quality, and leaves nothing behind", async () => {
    const b = new StageBench({ backend: "webgl2", quality: "balanced" });
    benches.push(b);
    const result = await b.stage.show(preset({ jets: 6, pointer: true, kick: 1 }));
    expect(result).toMatchObject({ shown: true, problems: [] });
    b.frames(100);
    b.resize(500, 900);
    b.stage.setQuality("battery");
    b.frames(10);
    expect(b.stage.status.problems).toEqual([]);
    b.stage.dispose();
    for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  });

  it("works where the graphics card can't draw into half floats", async () => {
    canvases.restore();
    canvases = fakeCanvases({ noFloat: true });
    const b = new StageBench({ backend: "webgl2" });
    benches.push(b);
    expect(await b.stage.show(preset())).toMatchObject({ shown: true, problems: [] });
    b.frames(30);
    expect(b.stage.status).toMatchObject({ state: "running", problems: [] });
  });

  it("is left out by Canvas 2D, which draws the fallback", async () => {
    const b = new StageBench({ backend: "canvas2d" });
    benches.push(b);
    expect(await b.stage.show(preset({}, true))).toMatchObject({ shown: true, problems: [] });
    b.frames(10);
    expect(b.stage.status.state).toBe("running");
  });
});
