import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fakeCanvases, StageBench, type FakeCanvases } from "../render/testing";
import { normalize } from "../scene/normalize";
import type { ParamSpec } from "../scene/schema";
import { keepOf } from "./feedback/effect";
import { EFFECTS } from "./index";

let canvases: FakeCanvases;
let bench: StageBench;
afterEach(() => {
  if (!canvases) return;
  bench.stage.dispose();
  for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  canvases.restore();
  canvases = undefined as unknown as FakeCanvases;
});
const start = (backend: "webgl2" | "canvas2d") => {
  canvases = fakeCanvases();
  bench = new StageBench({ backend });
};

const OWN = ["blur", "grain", "chromatic", "pixelate", "mirror", "kaleidoscope", "feedback", "crt", "posterize", "edge_glow", "light_rays", "color_grade", "hue_shift", "vignette", "bloom"];
const mine = EFFECTS.filter((e) => OWN.includes(e.spec.type));

type Pick = "min" | "max" | "middle" | "default";
/** The lowest, highest, middle or default value of every parameter. */
function values(params: readonly ParamSpec[], pick: Pick): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const spec of params) {
    if (spec.type === "number" || spec.type === "integer")
      out[spec.key] = pick === "default" ? spec.default : pick === "middle" ? (spec.min + spec.max) / 2 : spec[pick];
    else if (spec.type === "choice") {
      const at = { min: 0, default: spec.choices.findIndex((c) => c.value === spec.default), max: spec.choices.length - 1, middle: spec.choices.length >> 1 }[pick];
      out[spec.key] = spec.choices[at].value;
    }
  }
  return out;
}

const doc = (type: string, params: Record<string, unknown>, onLayer: boolean) => {
  const effect = { type, params };
  const layers = [
    { id: "ground", type: "gradient", params: {} },
    { id: "bars", type: "spectrum", opacity: 0.8, effects: onLayer ? [effect] : [] },
  ];
  return { format: "sonara.visualizer.preset", version: 1, meta: { name: type }, scene: { layers, effects: onLayer ? [] : [effect] } };
};

describe("every effect", () => {
  it("has short words and honest numbers", () => {
    for (const { spec } of mine) {
      expect(spec.label.length, spec.type).toBeLessThanOrEqual(20);
      expect(spec.help!.length, spec.type).toBeLessThanOrEqual(70);
      expect(spec.flashing, spec.type).toBe("none");
      expect(spec.cost, spec.type).toBeLessThanOrEqual(10);
      expect(spec.params.length, spec.type).toBeLessThanOrEqual(7);
    }
    expect(mine.map((e) => e.spec.type).sort()).toEqual([...OWN].sort());
  });

  it("keeps its values inside their ranges", () => {
    for (const { spec } of mine) {
      const big = Object.fromEntries(Object.entries(values(spec.params, "max")).map(([key, value]) => [key, typeof value === "number" ? value * 10 + 10 : "nonsense"]));
      const { doc: out } = normalize(doc(spec.type, big, false));
      for (const param of spec.params) {
        const value = out!.scene.effects[0].params[param.key];
        if (param.type === "number" || param.type === "integer") expect(value, `${spec.type}.${param.key}`).toBeLessThanOrEqual(param.max);
        if (param.type === "choice") expect(param.choices.map((c) => c.value), `${spec.type}.${param.key}`).toContain(value);
      }
    }
  });

  for (const backend of ["webgl2", "canvas2d"] as const)
    describe(`in ${backend}`, () => {
      beforeEach(() => start(backend));
      it.each(mine.filter((e) => e.spec.backends.includes(backend)).map((e) => [e.spec.type, e] as const))("%s runs, on the picture and on a layer, and leaves nothing behind", async (_, { spec }) => {
        for (const onLayer of [false, true])
          for (const pick of ["default", "min", "max", "middle"] as const) {
            const shown = await bench.stage.show(doc(spec.type, values(spec.params, pick), onLayer), { deliberate: true });
            expect(shown, `${pick} ${onLayer}`).toMatchObject({ shown: true, problems: [] });
            bench.frames(40);
            bench.resize(333, 120);
            bench.stage.setQuality("ultra");
            bench.frames(30);
            bench.resize(640, 360);
            bench.frames(30);
            expect(bench.stage.status.problems, `${pick} ${onLayer}`).toEqual([]);
          }
      });
    });

  it("left out where it can't run, with a reason", async () => {
    start("canvas2d");
    const { problems } = await bench.stage.show(doc("posterize", {}, false), { deliberate: true });
    expect(problems).toMatchObject([{ code: "effect_left_out" }]);
  });

  it("draws more passes than without it", async () => {
    start("webgl2");
    await bench.stage.show(doc("color_grade", {}, false), { deliberate: true });
    bench.frames(2);
    let before = canvases.gl[0].draws;
    bench.frames(10);
    const plain = canvases.gl[0].draws - before;
    await bench.stage.show(doc("light_rays", {}, false), { deliberate: true });
    bench.frames(100);
    before = canvases.gl[0].draws;
    bench.frames(10);
    // Bright parts, three passes of rays, joined: four more than one pass.
    expect(canvases.gl[0].draws - before - plain).toBe(40);
  });
});

describe("echo", () => {
  it("fades the same, whatever the frame rate", () => {
    expect(keepOf(1, 1)).toBeCloseTo(0.05, 2);
    expect(keepOf(2, 1 / 30) ** 2).toBeCloseTo(keepOf(2, 1 / 60) ** 4, 9);
    expect(keepOf(1, 0)).toBe(1);
  });
});
