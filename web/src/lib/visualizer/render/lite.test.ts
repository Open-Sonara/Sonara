import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MAX_HZ, MIN_HZ } from "../analysis/frame";
import { loadBuiltin } from "../presets/index";
import { liteReason } from "./capabilities";
import { LITE_BARS, liteBand, liteFall } from "./lite";
import { CAPABLE, fakeCanvases, StageBench, type FakeCanvases } from "./testing";

let canvases: FakeCanvases;
beforeEach(() => {
  canvases = fakeCanvases();
});
afterEach(() => canvases.restore());

describe("the lightweight picture", () => {
  it("reads the spectrum by octave and lets bars fall slowly", () => {
    expect(liteBand(0)[0]).toBeCloseTo(MIN_HZ, 5);
    expect(liteBand(LITE_BARS - 1)[1]).toBeCloseTo(MAX_HZ / 2, 3);
    for (let i = 1; i < LITE_BARS; i += 1) expect(liteBand(i)[0]).toBeCloseTo(liteBand(i - 1)[1], 5);
    expect(liteFall(0.2, 0.9, 1 / 30)).toBe(0.9);
    expect(liteFall(0.9, 0, 1 / 30)).toBeCloseTo(0.9 - 1.4 / 30, 5);
  });

  it("is chosen for Battery saver and where nothing is drawn by a graphics card, unless the person chose", () => {
    expect(liteReason(CAPABLE, "auto", false)).toBeNull();
    expect(liteReason(CAPABLE, "auto", true)).toBe("battery");
    expect(liteReason({ ...CAPABLE, accelerated: false }, "auto", false)).toBe("slow");
    expect(liteReason({ ...CAPABLE, accelerated: false }, "canvas2d", true)).toBeNull();
    expect(liteReason({ webgl2: false, canvas2d: false }, "auto", false)).toBe("slow");
  });

  it("takes over when Battery saver is chosen, and gives back afterwards", async () => {
    const bench = new StageBench({ quality: "balanced" });
    await bench.stage.show(await loadBuiltin("spectrum"));
    bench.frames(5);
    expect(bench.stage.status).toMatchObject({ backend: "webgl2", lite: null });
    bench.stage.setQuality("battery");
    await new Promise((done) => setTimeout(done, 20));
    await bench.stage.show(bench.stage.document);
    bench.frames(10);
    expect(bench.stage.status.backend).toBe("lite");
    expect(bench.stage.status.lite).toMatch(/Battery saver/);
    bench.stage.setQuality("low");
    await new Promise((done) => setTimeout(done, 20));
    await bench.stage.show(bench.stage.document);
    bench.frames(5);
    expect(bench.stage.status).toMatchObject({ backend: "webgl2", lite: null });
    bench.stage.dispose();
    for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  });
});
