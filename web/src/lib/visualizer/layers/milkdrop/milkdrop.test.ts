import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createFrame } from "../../analysis/frame";
import { CONVERTED } from "../../formats/__fixtures__/converted";
import { MILK } from "../../formats/__fixtures__/milk";
import { importButterchurn } from "../../formats/butterchurn";
import { importMilkdrop } from "../../formats/milkdrop";
import { readPreset } from "../../formats/milk/read";
import { GlContext } from "../../render/gl/context";
import { BYTES_PER_PIXEL } from "../../render/gl/targets";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";
import { normalize } from "../../scene/normalize";
import { StepClock } from "./clock";
import { STRIDE } from "./geometry";
import { MilkScene, MOTION, warpedPoint, wrapped } from "./scene";
import { Level, MilkSound } from "./sound";

const SIZE = { width: 640, height: 360 };
const sceneOf = (text: string, mesh = { x: 32, y: 24 }) => {
  const errors: string[] = [];
  const scene = new MilkScene(readPreset(text).preset!, { seed: 0.5, size: SIZE, mesh, onError: (part, message) => errors.push(`${part}: ${message}`) });
  return { scene, errors };
};
/** Motion as the per-frame equations leave it, with some numbers changed. */
const motion = (over: Partial<Record<(typeof MOTION)[number], number>>) => {
  const all = { zoom: 1, zoomexp: 1, rot: 0, warp: 0, cx: 0.5, cy: 0.5, dx: 0, dy: 0, sx: 1, sy: 1, ...over };
  return MOTION.map((name) => all[name]);
};
const from = (x: number, y: number, over: Parameters<typeof motion>[0], aspect = [1, 1]) => {
  const io = new Float64Array([x, y]);
  warpedPoint(io, motion(over), 0, new Float64Array([0, 1, aspect[0], aspect[1]]));
  return [...io].map((n) => Math.round(n * 1e6) / 1e6);
};

describe("the mesh's maths (worked out by hand)", () => {
  it("zooms, moves, stretches and turns as MilkDrop's guide says", () => {
    // A point up and to the right of the middle, with the last picture's v running down.
    expect(from(0.5, 0.5, {})).toEqual([0.75, 0.25]);
    // Zooming in by 2 takes it from halfway to the middle.
    expect(from(0.5, 0.5, { zoom: 2 })).toEqual([0.625, 0.375]);
    // dx 0.1 moves the picture right: the point takes what was left of it.
    expect(from(0.5, 0.5, { zoom: 2, dx: 0.1 })).toEqual([0.525, 0.375]);
    // dy 0.1 moves it down: v is smaller.
    expect(from(0.5, 0.5, { zoom: 2, dy: 0.1 })).toEqual([0.625, 0.275]);
    // A quarter turn counter-clockwise: up-right takes from down-right.
    expect(from(0.5, 0.5, { zoom: 2, rot: Math.PI / 2 })).toEqual([0.625, 0.625]);
    // Stretched twice as wide around the middle.
    expect(from(0.5, 0.5, { sx: 2 })).toEqual([0.625, 0.25]);
    // The middle stays where it is, wherever the center of zoom is.
    expect(from(0, 0, { zoom: 3, cx: 0.5 })).toEqual([0.5, 0.5]);
    // zoomexp bends the zoom: at rad 0.5 it is the full zoom, inside less, outside more.
    expect(from(0.5, 0, { zoom: 2, zoomexp: 4 })).toEqual(from(0.5, 0, { zoom: 2 }));
    expect(from(0.25, 0, { zoom: 2, zoomexp: 4 })[0]).toBeGreaterThan(from(0.25, 0, { zoom: 2 })[0]);
    expect(from(0.75, 0, { zoom: 2, zoomexp: 4 })[0]).toBeLessThan(from(0.75, 0, { zoom: 2 })[0]);
  });

  it("keeps a wide picture round: the short side counts as shorter", () => {
    const [u] = from(1, 0, { zoom: 2 }, [1, 0.5625]);
    expect(u).toBeCloseTo(0.75, 6);
  });

  it("starts colors over from the other end in .milk files, and stops them in converted ones", () => {
    expect(wrapped(0.5, true)).toBe(0.5);
    expect(wrapped(1.2, true)).toBeCloseTo(50 / 255, 9);
    expect(wrapped(-0.1, true)).toBeCloseTo(231 / 255, 9);
    expect([wrapped(1.2, false), wrapped(-0.1, false)]).toEqual([1, 0]);
  });
});

describe("what equations hear", () => {
  it("compares the music with its last seconds: 1 is as usual", () => {
    const level = new Level();
    for (let i = 0; i < 300; i += 1) level.step(2, 60);
    expect(level.now).toBeCloseTo(1, 6);
    expect(level.soft).toBeCloseTo(1, 6);
    level.step(4, 60);
    expect(level.now).toBeGreaterThan(1.9);
    expect(level.soft).toBeGreaterThan(1.3);
    expect(level.soft).toBeLessThan(level.now);
  });

  it("calls the first sound after silence usual, and silence 1", () => {
    const level = new Level();
    level.step(0, 60);
    expect(level.now).toBe(1);
    level.step(0.5, 60);
    expect(level.now).toBe(1);
    level.step(1, 60);
    expect(level.now).toBeCloseTo(1 / 0.75, 6);
  });

  it("works without analysis: all three are 1, the waves flat", () => {
    const sound = new MilkSound();
    const frame = createFrame();
    for (let i = 0; i < 30; i += 1) {
      sound.listen(frame, 1 / 60, true);
      sound.step(60);
    }
    expect(sound.levels.map((l) => [l.now, l.soft])).toEqual([[1, 1], [1, 1], [1, 1]]);
    expect(Math.max(...sound.waveL.map(Math.abs))).toBe(0);
    const { scene } = sceneOf(MILK.levels);
    scene.step(sound, 60, 0.25);
    expect([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11].map((n) => scene.q(n - 1))).toEqual([1, 1, 1, 1, 1, 1, 0, 0, 60, 0.25, 32]);
    // reaction 0: whatever happens, everything is as usual.
    sound.levels[0].now = 3;
    scene.step(sound, 60, 0.25, 0);
    expect(scene.q(0)).toBe(1);
  });
});

describe("a step of a preset", () => {
  const silence = () => {
    const sound = new MilkSound();
    sound.listen(createFrame(), 1 / 60, false);
    return sound;
  };

  it("gives q values, t values and its own variables the right lifetime", () => {
    const { scene, errors } = sceneOf(MILK.qValues);
    const sound = silence();
    for (let i = 0; i < 3; i += 1) scene.step(sound, 60);
    expect(errors).toEqual([]);
    // q1 from the start, q2 from it, a counter that lives on, a variable the start and the frames share.
    expect([0, 1, 2, 3].map((i) => scene.q(i))).toEqual([0.5, 0.75, 3, 6]);
    // What the mesh does to q5 stays with the mesh.
    expect(scene.q(4)).toBe(0);
    // The shape's first vertex is its middle: 0.5 + 0.01·t3 across, with t3 from its own start.
    const { data } = scene.geometry;
    expect(data[0]).toBeCloseTo((0.5 + 0.07) * 2 - 1, 6);
    expect(data[1]).toBeCloseTo(0, 6);
  });

  it("counts y of shapes and waves from the bottom", () => {
    const { scene } = sceneOf("[preset00]\nshapecode_0_enabled=1\nshape_0_per_frame1=y = 0.9;\n");
    scene.step(silence(), 60);
    expect(scene.geometry.data[1]).toBeCloseTo(0.8, 6);
  });

  it("runs per-vertex equations only where they make a difference", () => {
    expect(sceneOf(MILK.motion).scene.mesh).toEqual({ x: 32, y: 24 });
    const mesh = sceneOf(MILK.mesh).scene;
    mesh.step(silence(), 60);
    expect(mesh.even).toBe(false);
    const motionOnly = sceneOf(MILK.motion).scene;
    motionOnly.step(silence(), 60);
    expect(motionOnly.even).toBe(true);
    // Long equations get a coarser mesh.
    const long = Array.from({ length: 60 }, (_, i) => `per_pixel_${i + 1}=zoom = zoom + 0.0001*sin(rad*${i} + ang*${i + 1}) + 0.0001*cos(x*${i} - y*${i + 2});`).join("\n");
    const coarse = sceneOf(`[preset00]\n${long}\n`, { x: 64, y: 48 }).scene;
    expect(coarse.mesh.x).toBeLessThan(64);
    expect(coarse.mesh.x).toBeGreaterThanOrEqual(24);
  });

  it("stays within its time and leaves numbers, whatever the equations do", () => {
    const { scene } = sceneOf(MILK.hostile, { x: 48, y: 36 });
    const sound = silence();
    const started = performance.now();
    for (let i = 0; i < 5; i += 1) scene.step(sound, 60);
    expect(performance.now() - started).toBeLessThan(3000);
    expect(Array.from(scene.motion).every(Number.isFinite)).toBe(true);
    expect(MOTION.every((name) => Number.isFinite(scene.value(name)))).toBe(true);
  });

  it("knows which presets draw the spectrum", () => {
    expect(sceneOf(MILK.customWaves).scene.readsSpectrum).toBe(true);
    expect(sceneOf(MILK.mesh).scene.readsSpectrum).toBe(false);
    expect(sceneOf(MILK.waveModes).scene.readsSpectrum).toBe(true);
  });

  it("draws everything as triangles of nine numbers each", () => {
    const { scene } = sceneOf(MILK.shapes);
    scene.step(silence(), 60);
    const { geometry } = scene;
    expect(geometry.count % 3).toBe(0);
    expect(Array.from(geometry.data.subarray(0, geometry.count * STRIDE)).every(Number.isFinite)).toBe(true);
  });
});

describe("the step clock", () => {
  it("takes one step per frame at 60 frames a second, and says 60 to the presets", () => {
    const clock = new StepClock();
    const steps = Array.from({ length: 120 }, () => clock.tick(1 / 60, 1));
    expect(steps.every((n) => n === 1)).toBe(true);
    expect(clock.rate).toBe(60);
  });

  it("takes steps at their own pace on faster screens and at other speeds, and none while time stands", () => {
    const fast = new StepClock();
    const at144 = Array.from({ length: 144 }, () => fast.tick(1 / 144, 1)).reduce((a, b) => a + b);
    expect(at144).toBeGreaterThanOrEqual(59);
    expect(at144).toBeLessThanOrEqual(61);
    const slow = new StepClock();
    const half = Array.from({ length: 120 }, () => slow.tick(1 / 60, 0.5)).reduce((a, b) => a + b);
    expect(half).toBeGreaterThanOrEqual(59);
    expect(half).toBeLessThanOrEqual(61);
    expect(slow.slow).toBe(true);
    expect(new StepClock().tick(0, 1)).toBe(0);
  });

  it("slows down with the screen, but not below 20 steps a second", () => {
    const clock = new StepClock();
    for (let i = 0; i < 100; i += 1) clock.tick(1 / 10, 1);
    expect(clock.rate).toBe(20);
  });
});

describe("the layer", () => {
  let canvases: FakeCanvases;
  let bench: StageBench | null = null;
  beforeEach(() => {
    canvases = fakeCanvases();
  });
  afterEach(() => {
    bench?.stage.dispose();
    bench = null;
    canvases.restore();
  });

  const presets = [...Object.entries(MILK).map(([name, text]) => [name, importMilkdrop(text).preset] as const), ...Object.entries(CONVERTED).map(([name, text]) => [`converted ${name}`, importButterchurn(text).preset] as const)];

  it.each(presets)("draws %s for 100 frames and leaves nothing behind", { timeout: 30_000 }, async (name, preset) => {
    bench = new StageBench({ backend: "webgl2", quality: "high" });
    const result = await bench.stage.show(preset);
    expect(result).toMatchObject({ shown: true, notes: [] });
    bench.frames(100);
    const { problems } = bench.stage.status;
    if (/broken|hostile|unusual/.test(name)) expect(problems.map((p) => p.code)).toContain("report");
    else expect(problems).toEqual([]);
    expect(bench.stage.status.state).toBe("running");
    expect(canvases.gl[0].draws).toBeGreaterThan(300);
    bench.resize(300, 500);
    bench.frames(5);
    bench.stage.dispose();
    for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
    bench = null;
  });

  it("says which part it leaves out", async () => {
    bench = new StageBench({ backend: "webgl2" });
    await bench.stage.show(importMilkdrop(MILK.broken).preset);
    bench.frames(3);
    expect(bench.stage.status.problems.map((p) => p.message)).toEqual([
      "The preset’s warp shader was left out: Something is wrong before “;” (line 2).",
      "The preset’s code “per_frame” was left out: Something is wrong before “;” (line 2).",
    ]);
  });

  it("keeps its values in their ranges", () => {
    const { doc, notes } = normalize({ format: "sonara.visualizer.preset", version: 1, meta: { name: "Test" }, scene: { layers: [{ id: "m", type: "milkdrop", params: { speed: 9, reaction: -1, brightness: "x", tint: 0.5 } }] } });
    expect(doc!.scene.layers[0].params).toMatchObject({ speed: 2, reaction: 0, brightness: 1, tint: 0.5, picture_1: "artwork" });
    expect(String(doc!.scene.layers[0].params.preset)).toMatch(/^MILKDROP_PRESET_VERSION=201/);
    expect(notes.map((n) => n.path)).toEqual(expect.arrayContaining(["scene.layers.0.params.speed", "scene.layers.0.params.reaction", "scene.layers.0.params.brightness"]));
  });
});

describe("what the layer added to the core", () => {
  let canvases: FakeCanvases;
  beforeEach(() => {
    canvases = fakeCanvases();
  });
  afterEach(() => canvases.restore());

  it("draws into rgb10a2 targets and tells a sampler's unit", async () => {
    const context = GlContext.open(document.createElement("canvas"))!;
    const scope = context.scope("test");
    const target = scope.target({ width: 8, height: 4, format: "rgb10a2" });
    expect(target.texture.format).toBe("rgb10a2");
    expect(BYTES_PER_PIXEL.rgb10a2).toBe(4);
    const program = await scope.program("uniform sampler2D uOne;\nuniform sampler2D uTwo;\nout vec4 fragColor;\nvoid main() { fragColor = texture(uOne, vec2(0.0)) + texture(uTwo, vec2(0.0)); }", { raw: true });
    expect([program.unit("uOne"), program.unit("uTwo")]).toEqual([4, 5]);
    expect(program.unit("uNothing")).toBe(-1);
    scope.dispose();
    context.dispose();
    expect([...canvases.gl[0].alive]).toEqual([]);
  });
});
