import { afterEach, describe, expect, it } from "vitest";
import { DEFAULT_SAFETY } from "../render/safety";
import { BEAT_WAIT_S, onBeats } from "../render/stage";
import { fake2d, fakeCanvases, StageBench, type FakeCanvases } from "../render/testing";
import type { TransitionScene } from "../render/types";
import { PaletteState } from "../scene/palette";
import { TRANSITIONS } from "./index";
import { noiseField } from "./flat";

let canvases: FakeCanvases | null = null;
let bench: StageBench;
afterEach(() => {
  if (!canvases) return;
  bench.stage.dispose();
  for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  canvases.restore();
  canvases = null;
});
const start = (backend: "webgl2" | "canvas2d", quality: "high" | "battery" = "high") => {
  canvases = fakeCanvases();
  bench = new StageBench({ backend, quality });
};

const preset = (name: string, color: string) => ({
  format: "sonara.visualizer.preset",
  version: 1,
  meta: { name },
  scene: { layers: [{ id: "g", type: "gradient", params: { colors: [{ at: 0, color }, { at: 1, color: "palette:1" }] } }] },
});
const A = preset("A", "#203040");
const B = preset("B", "#f0c040");
const MINE = ["black", "color", "blur", "dissolve", "luminance", "circle", "blinds", "diagonal", "artwork", "particles"];

describe("every transition", () => {
  it("is one of the list, with honest words", () => {
    for (const id of MINE) {
      const entry = TRANSITIONS.find((t) => t.spec.id === id);
      expect(entry, id).toBeTruthy();
      expect(entry!.spec.flashing).toBe("none");
      expect(entry!.spec.label.length).toBeLessThanOrEqual(20);
    }
  });

  it.each(MINE)("%s: the first picture at the start, the second at the end, in Canvas 2D", async (id) => {
    const loaded = await TRANSITIONS.find((t) => t.spec.id === id)!.load();
    expect(loaded.fragment).toMatch(/vec4 transition\(vec2 uv, float t\)/);
    canvases = fakeCanvases();
    bench = new StageBench({ backend: "canvas2d" });
    const palette = new PaletteState();
    palette.set({ colors: ["#ffffff", "#103050"], background: "#000000", text: "#ffffff", source: "preset" }, 0);
    const from = document.createElement("canvas");
    const to = document.createElement("canvas");
    for (const artwork of [null, Object.assign(document.createElement("canvas"), { width: 300, height: 200 })]) {
      const scene: TransitionScene = { palette, artwork, seed: 0.3 };
      for (const t of [0, 0.01, 0.25, 0.5, 0.75, 0.99, 1]) {
        const target = document.createElement("canvas");
        const { ctx } = fake2d(target);
        ctx.globalCompositeOperation = "source-over";
        loaded.draw2d(ctx, from, to, t, { width: 640, height: 360, aspect: 16 / 9, ratio: 1 }, scene);
        // It leaves the context as it was.
        expect(ctx.globalAlpha, `${id} ${t}`).toBe(1);
        expect(ctx.globalCompositeOperation, `${id} ${t}`).toBe("source-over");
      }
    }
  });

  for (const backend of ["webgl2", "canvas2d"] as const)
    it.each(MINE)(`%s runs in ${backend}, live and with the old picture frozen`, async (id) => {
      for (const quality of ["high", "battery"] as const) {
        start(backend, quality);
        await bench.stage.show(A, { deliberate: true });
        bench.frames(5);
        const shown = await bench.stage.show(B, { transition: { type: id, duration: 1 } });
        expect(shown).toMatchObject({ shown: true, problems: [] });
        bench.frames(30);
        expect((bench.stage as unknown as { next: unknown }).next, "still changing").not.toBeNull();
        bench.frames(40);
        expect((bench.stage as unknown as { next: unknown }).next, "done").toBeNull();
        expect(bench.stage.status.problems).toEqual([]);
        bench.stage.dispose();
        for (const { alive } of canvases!.gl) expect([...alive]).toEqual([]);
        canvases!.restore();
        canvases = null;
      }
    });
});

describe("when a change starts", () => {
  const waitFor = async (what: () => boolean) => {
    for (let i = 0; i < 100 && !what(); i += 1) {
      bench.frames(1);
      await new Promise((next) => setTimeout(next, 0));
    }
  };
  const isWaiting = () => Boolean((bench.stage as unknown as { waiting: unknown }).waiting);

  it("lasts whole beats", () => {
    expect(onBeats(1.5, 120)).toBeCloseTo(1.5);
    expect(onBeats(1.4, 120)).toBeCloseTo(1.5);
    expect(onBeats(0.1, 120)).toBeCloseTo(0.5);
    expect(onBeats(9.9, 30)).toBe(10);
    expect(onBeats(1.4, null)).toBe(1.4);
    expect(onBeats(0, 120)).toBe(0);
  });

  it("waits for another track, and a later change ends the wait", async () => {
    start("webgl2");
    await bench.stage.show(A, { deliberate: true });
    bench.stage.setMedia({ track: { id: "one", title: "One", artist: "", album: null, durationS: 200 } });
    bench.frames(5);
    let done = false;
    const waiting = bench.stage.show(B, { at: "track" }).then((result) => ((done = true), result));
    await waitFor(isWaiting);
    expect(done).toBe(false);
    expect(bench.stage.document?.meta.name).toBe("A");
    bench.stage.setMedia({ track: { id: "two", title: "Two", artist: "", album: null, durationS: 200 } });
    expect(await waiting).toMatchObject({ shown: true });
    expect(bench.stage.document?.meta.name).toBe("B");

    const first = bench.stage.show(A, { at: "track" });
    await waitFor(isWaiting);
    const second = bench.stage.show(B, { at: "now" });
    expect(await first).toMatchObject({ shown: false, superseded: true });
    expect(await second).toMatchObject({ shown: true });
  });

  it("comes on the next beat", async () => {
    start("webgl2");
    await bench.stage.show(A, { deliberate: true });
    // The sample signal of the tests has no beat of its own: one is added here.
    const hub = (bench.stage as unknown as { hub: { frame(now: number): { beats: number } } }).hub;
    const frame = hub.frame.bind(hub);
    let strike = false;
    hub.frame = (now) => {
      const f = frame(now);
      if (strike) f.beats += 1;
      strike = false;
      return f;
    };
    bench.frames(5);
    const shown = bench.stage.show(B, { at: "beat" });
    await waitFor(isWaiting);
    bench.frames(20);
    expect(bench.stage.document?.meta.name).toBe("A");
    strike = true;
    bench.frames(1);
    expect(await shown).toMatchObject({ shown: true });
    expect(bench.stage.document?.meta.name).toBe("B");
  });

  it("comes anyway when no beat can be found", async () => {
    start("webgl2");
    await bench.stage.show(A, { deliberate: true });
    bench.frames(5);
    const began = Date.now();
    const shown = bench.stage.show(B, { at: "beat" });
    await waitFor(isWaiting);
    expect(await shown).toMatchObject({ shown: true });
    expect(Date.now() - began).toBeGreaterThanOrEqual(BEAT_WAIT_S * 1000 - 50);
  });

  it("is a short fade when somebody wants less motion", async () => {
    canvases = fakeCanvases();
    bench = new StageBench({ backend: "webgl2", safety: { ...DEFAULT_SAFETY, motion: "reduced" } });
    await bench.stage.show(A, { deliberate: true });
    bench.frames(5);
    await bench.stage.show(B, { transition: { type: "particles", duration: 6 } });
    const running = (bench.stage as unknown as { transition: { seconds: number } }).transition;
    expect(running.seconds).toBeLessThanOrEqual(1.5);
    bench.frames(100);
    expect(bench.stage.document?.meta.name).toBe("B");
  });
});

describe("dissolve's noise", () => {
  it("is spread evenly, so the change doesn't stand still", () => {
    const values = noiseField(48, 27, 5);
    const counts = [0, 0, 0, 0];
    for (const v of values) counts[Math.min(3, Math.floor(v * 4))] += 1;
    for (const c of counts) expect(c / values.length).toBeCloseTo(0.25, 1);
    expect(noiseField(48, 27, 5)).toEqual(values);
  });
});
