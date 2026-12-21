import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { qualityOf } from "../../render/quality";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";
import { CATALOG } from "../../scene/catalog";
import { linkMappings, linkOn, linksOf, withLink } from "../../scene/links";
import { normalize } from "../../scene/normalize";
import type { Backend, Scene } from "../../scene/types";
import { FlowField } from "../shared/flow";
import { Random } from "../shared/random";
import { CANVAS_CAP, GL_CAP, limitFor } from "./layer";
import { petalDistance, reachOf, shapeAt, SHAPES, SHAPES_GLSL } from "./shapes";
import { defaultSettings, EMITTERS, INSTANCE, ParticleSystem, STRIDE, type Settings } from "./sim";
import { LINKS } from "./spec";

const settings = (over: Partial<Settings> = {}): Settings => ({ ...defaultSettings(), ...over });
const run = (sim: ParticleSystem, s: Settings, seconds: number, fps = 60) => {
  for (let i = 0; i < seconds * fps; i += 1) sim.step(1 / fps, s);
};
const positions = (sim: ParticleSystem) => Array.from({ length: sim.count }, (_, i) => [sim.state[i * STRIDE], sim.state[i * STRIDE + 1]] as const);

describe("random numbers", () => {
  it("are the same for the same seed, and in batches the same as one by one", () => {
    const a = new Random(7);
    const b = new Random(7);
    const one = Array.from({ length: 20 }, () => a.next());
    expect(Array.from(b.fill(new Float64Array(20)))).toEqual(one);
    expect(one.every((x) => x >= 0 && x < 1)).toBe(true);
    expect(new Random(8).next()).not.toBe(one[0]);
    const mean = Array.from({ length: 5000 }, () => a.next()).reduce((s, x) => s + x, 0) / 5000;
    expect(mean).toBeCloseTo(0.5, 1);
  });
});

describe("the currents", () => {
  it("swirl without bunching up: no divergence, speeds about 1, at any size", () => {
    for (const scale of [0.3, 0.8, 2]) {
      const field = new FlowField(3);
      field.update(16 / 9, scale, 2);
      let speed = 0;
      let spread = 0;
      let turn = 0;
      let n = 0;
      const h = 0.002;
      const at = (x: number, y: number) => (field.sample(x, y), [field.at[0], field.at[1]]);
      for (let y = -0.9; y <= 0.9; y += 0.0731)
        for (let x = -1.6; x <= 1.6; x += 0.0731) {
          const [vx, vy] = at(x, y);
          const [rx, ry] = at(x + h, y);
          const [lx, ly] = at(x - h, y);
          const [ux, uy] = at(x, y + h);
          const [dx, dy] = at(x, y - h);
          speed += Math.hypot(vx, vy);
          spread += Math.abs((rx - lx + uy - dy) / (2 * h));
          turn += Math.abs((ry - ly - (ux - dx)) / (2 * h));
          n += 1;
        }
      expect(speed / n).toBeGreaterThan(0.25);
      expect(speed / n).toBeLessThan(2);
      expect(spread / turn).toBeLessThan(0.01);
    }
  });

  it("are the same for the same seed and change slowly", () => {
    const a = new FlowField(5);
    const b = new FlowField(5);
    a.update(1, 0.5, 1);
    b.update(1, 0.5, 1);
    a.sample(0.2, 0.3);
    b.sample(0.2, 0.3);
    expect(Array.from(a.at)).toEqual(Array.from(b.at));
    const before = Array.from(a.at);
    a.update(1, 0.5, 1 + 1 / 60);
    a.sample(0.2, 0.3);
    expect(Math.hypot(a.at[0] - before[0], a.at[1] - before[1])).toBeLessThan(0.05);
    expect(Math.abs(a.noise(0.5, 0.5, 0.5))).toBeLessThanOrEqual(1.1);
  });
});

describe("the simulation", () => {
  it("is the same for the same seed", () => {
    const s = settings({ burst: 0.5, sparks: 0.3, turbulence: 1 });
    const a = new ParticleSystem(500, 11);
    const b = new ParticleSystem(500, 11);
    run(a, s, 3);
    run(b, s, 3);
    expect(a.count).toBe(b.count);
    expect(Array.from(a.state.subarray(0, a.count * STRIDE))).toEqual(Array.from(b.state.subarray(0, b.count * STRIDE)));
  });

  it("never has more than its limit, and bursts take at most a share of it per frame", () => {
    const sim = new ParticleSystem(400, 1);
    const s = settings({ rate: 2, burst: 1, sparks: 1, life: 20 });
    let before = 0;
    for (let i = 0; i < 600; i += 1) {
      sim.step(1 / 60, s);
      expect(sim.count).toBeLessThanOrEqual(400);
      expect(sim.count - before).toBeLessThanOrEqual(Math.ceil(400 * 0.2));
      before = sim.count;
    }
    expect(sim.count).toBe(400);
    sim.setLimit(100);
    expect(sim.count).toBe(100);
    sim.setLimit(1000);
    run(sim, s, 2);
    expect(sim.count).toBeGreaterThan(100);
    expect(sim.count).toBeLessThanOrEqual(1000);
  });

  it("fills about 70 % of the pool with a steady flow, and nothing happens at dt 0", () => {
    const sim = new ParticleSystem(1000, 2);
    const s = settings({ rate: 1, life: 2, speed: 0, turbulence: 0 });
    run(sim, s, 6);
    expect(sim.count).toBeGreaterThan(550);
    expect(sim.count).toBeLessThanOrEqual(700);
    const state = Array.from(sim.state);
    sim.step(0, s);
    sim.step(Number.NaN, s);
    expect(Array.from(sim.state)).toEqual(state);
  });

  it("starts each emitter where it should", () => {
    const where = (emitter: (typeof EMITTERS)[number], over: Partial<Settings> = {}) => {
      const sim = new ParticleSystem(300, 4);
      run(sim, settings({ emitter: EMITTERS.indexOf(emitter), speed: 0, turbulence: 0, rate: 3, life: 10, ...over }), 0.5);
      return positions(sim);
    };
    for (const [x, y] of where("point", { x: 0.5, y: -0.2 })) expect(Math.hypot(x - 0.5, y + 0.2)).toBeLessThan(0.05);
    for (const [, y] of where("line", { y: 0.4 })) expect(y).toBeCloseTo(0.4, 5);
    for (const [x, y] of where("ring", { extent: 1 })) expect(Math.hypot(x, y)).toBeGreaterThan(0.4);
    for (const [x, y] of where("area", { extent: 0.5 })) expect(Math.max(Math.abs(x) / (16 / 9), Math.abs(y))).toBeLessThanOrEqual(0.5 + 1e-6);
    // Where the cover would be: a square of the extent's size.
    for (const [x, y] of where("cover", { extent: 0.5 })) expect(Math.max(Math.abs(x), Math.abs(y))).toBeLessThanOrEqual(0.25 + 1e-6);
    for (const [, y] of where("edge", { side: 0 })) expect(y).toBeGreaterThan(1);
    for (const [x] of where("edge", { side: 2 })) expect(x).toBeLessThan(-16 / 9);
    const around = where("edge", { side: 4 });
    expect(around.some(([, y]) => y > 1) && around.some(([x]) => x > 16 / 9)).toBe(true);
  });

  it("keeps them in the frame with bounce and wrap, and out of the circle", () => {
    const strong = { speed: 1.5, drag: 0, turbulence: 0, life: 30, rate: 3 };
    for (const edges of [1, 2]) {
      const sim = new ParticleSystem(300, 9);
      run(sim, settings({ ...strong, edges }), 5);
      for (const [x, y] of positions(sim)) {
        expect(Math.abs(x)).toBeLessThan(16 / 9 + 0.1);
        expect(Math.abs(y)).toBeLessThan(1.1);
      }
    }
    const sim = new ParticleSystem(300, 9);
    run(sim, settings({ ...strong, edges: 1, obstacle: 0.4, size: 0 }), 5);
    for (const [x, y] of positions(sim)) expect(Math.hypot(x, y)).toBeGreaterThanOrEqual(0.4 - 1e-3);
  });

  it("falls with gravity, turns around a center and stays finite under every force", () => {
    const sim = new ParticleSystem(200, 3);
    run(sim, settings({ gravity: 2, drag: 0, turbulence: 0, speed: 0, life: 20 }), 0.5);
    const vy = Array.from({ length: sim.count }, (_, i) => sim.state[i * STRIDE + 3]);
    expect(Math.max(...vy)).toBeLessThan(0);
    const wild = new ParticleSystem(500, 3);
    const s = settings({ gravity: -2, wind: 2, drag: 5, turbulence: 2, eddies: 0.1, attract: -2, swirl: 2, obstacle: 1.5, speed: 2, pointerOn: true, pointerPressed: true, tumble: 1, streak: 1, sizeEnd: 3 });
    run(wild, s, 4, 30);
    expect(wild.state.every(Number.isFinite)).toBe(true);
    const out = new Float32Array(500 * INSTANCE);
    const n = wild.write(out, s);
    expect(out.subarray(0, n * INSTANCE).every(Number.isFinite)).toBe(true);
  });

  it("draws only what can be seen, faded in and out", () => {
    const sim = new ParticleSystem(300, 6);
    const s = settings({ emitter: 5, side: 0, speed: 0, turbulence: 0, life: 5 });
    run(sim, s, 0.5);
    const out = new Float32Array(300 * INSTANCE);
    // Born above the frame and not moving: none of them is seen.
    expect(sim.count).toBeGreaterThan(0);
    expect(sim.write(out, s)).toBe(0);
    const inside = new ParticleSystem(300, 6);
    const t = settings({ speed: 0, turbulence: 0, life: 5 });
    run(inside, t, 2);
    const n = inside.write(out, t);
    expect(n).toBeGreaterThan(0);
    for (let i = 0; i < n; i += 1) expect(out[i * INSTANCE + 5]).toBeLessThanOrEqual(1);
    // A small pool for drawing gets the first ones only.
    expect(inside.write(new Float32Array(5 * INSTANCE), t)).toBe(5);
  });
});

describe("the shapes", () => {
  it("are solid in the middle and gone outside their square, the same in WebGL", () => {
    const look = new Float32Array(2);
    for (const shape of SHAPES.keys()) {
      const reach = reachOf(shape, 0.5);
      shapeAt(shape, reach * 0.999, reach * 0.999, 0.5, 0.01, look);
      expect(look[0]).toBeLessThan(0.05);
      expect(look.every(Number.isFinite)).toBe(true);
    }
    shapeAt(0, 0, 0, 0, 0.01, look);
    expect(look[0]).toBeCloseTo(1, 1);
    // A petal is symmetric across its length.
    expect(petalDistance(0.3, 0.2)).toBeCloseTo(petalDistance(0.3, -0.2), 6);
    expect(SHAPES_GLSL).toContain("vec2 shapeAt(int shape, vec2 p, float glow, float aa)");
  });
});

describe("limits", () => {
  it("take the quality's share, the backend's cap and never more than asked", () => {
    expect(limitFor(3000, qualityOf("balanced"), "webgl2")).toBe(3000);
    expect(limitFor(1e9, qualityOf("ultra"), "webgl2")).toBe(GL_CAP);
    expect(limitFor(1e9, qualityOf("ultra"), "canvas2d")).toBe(CANVAS_CAP);
    expect(limitFor(1e9, qualityOf("battery"), "webgl2")).toBe(qualityOf("battery").particles / 2);
  });
});

describe("ready-made connections", () => {
  const base = (): Scene => normalize({ format: "sonara.visualizer.preset", version: 1, meta: { name: "T" }, scene: { layers: [{ id: "dust", type: "particles" }] } }).doc!.scene;

  it("are listed by the layer, write normal connections, and come off again", () => {
    expect(linksOf("particles", CATALOG).map((l) => l.id)).toEqual(["bass_size", "mid_direction", "treble_sparks", "beat_burst"]);
    expect(linksOf("nothing", CATALOG)).toEqual([]);
    let scene = base();
    for (const link of LINKS) {
      expect(linkOn(scene, "dust", link)).toBe(false);
      scene = withLink(scene, "dust", link, true);
      expect(linkOn(scene, "dust", link)).toBe(true);
    }
    expect(scene.mappings).toHaveLength(4);
    expect(new Set(scene.mappings.map((m) => m.id)).size).toBe(4);
    // Turned on twice: still one of each.
    expect(withLink(scene, "dust", LINKS[0], true).mappings).toHaveLength(4);
    // What they write is what a person could have written: it survives the checks unchanged.
    const again = normalize({ format: "sonara.visualizer.preset", version: 1, meta: { name: "T" }, scene }).doc!.scene;
    expect(again.mappings).toEqual(scene.mappings);
    scene = withLink(scene, "dust", LINKS[3], false);
    expect(scene.mappings.map((m) => m.target)).not.toContain("layers.dust.params.burst");
    expect(linkMappings("dust", LINKS[0])[0]).toMatchObject({ source: "bass", target: "layers.dust.params.size", mode: "multiply" });
  });
});

describe("parameters", () => {
  it("are kept in their bounds by the checks", () => {
    const { doc } = normalize({
      format: "sonara.visualizer.preset",
      version: 1,
      meta: { name: "T" },
      scene: { layers: [{ id: "p", type: "particles", params: { count: 1e12, emitter: "volcano", life: -5, size: "big", direction: 900, colors: "#zzz" } }] },
    });
    const params = doc!.scene.layers[0].params;
    expect(params.count).toBe(32768);
    expect(params.emitter).toBe("area");
    expect(params.life).toBe(0.2);
    expect(params.size).toBe(0.8);
    expect(params.direction).toBe(180);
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

  const doc = (params: Record<string, unknown>) => ({
    format: "sonara.visualizer.preset",
    version: 1,
    meta: { name: "T" },
    scene: { layers: [{ id: "p", type: "particles", params: { count: 400, ...params } }] },
  });

  for (const backend of ["webgl2", "canvas2d"] as Backend[])
    it(`runs every emitter and shape 100 frames with ${backend} and leaves nothing behind`, async () => {
      const b = new StageBench({ backend, quality: "balanced" });
      benches.push(b);
      for (const [i, shape] of SHAPES.entries()) {
        const emitter = EMITTERS[i % EMITTERS.length];
        const extra = i % 2 ? { trails: 0.5, color_by: "cover", mix: "paint", tumble: 0.6 } : { streak: 0.5, burst: 0.5, pointer: true, edges: "bounce" };
        const result = await b.stage.show(doc({ shape, emitter, ...extra }));
        expect(result).toMatchObject({ shown: true, problems: [] });
        b.frames(100 / SHAPES.length + 1);
      }
      b.resize(300, 900);
      b.frames(5);
      expect(b.stage.status.problems).toEqual([]);
      b.stage.dispose();
      for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
    });

  it("works where the graphics card can't draw into half floats", async () => {
    canvases.restore();
    canvases = fakeCanvases({ noFloat: true });
    const b = new StageBench({ backend: "webgl2" });
    benches.push(b);
    await b.stage.show(doc({ trails: 0.8 }));
    b.frames(30);
    expect(b.stage.status).toMatchObject({ state: "running", problems: [] });
  });
});
