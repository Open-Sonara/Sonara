import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { CATALOG } from "../scene/catalog";
import type { LayerEntry, LayerSpec } from "../scene/definitions";
import type { Lookup } from "../scene/live";
import { normalize } from "../scene/normalize";
import type { Backend } from "../scene/types";
import { DEFAULT_SAFETY } from "../render/safety";
import { fakeCanvases, StageBench, type FakeCanvases } from "../render/testing";
import type { Space, UpdateContext } from "../render/types";

let canvases: FakeCanvases;
let benches: StageBench[] = [];

beforeEach(() => {
  canvases = fakeCanvases();
});
afterEach(() => {
  for (const bench of benches) bench.stage.dispose();
  benches = [];
  canvases.restore();
});

function bench(options: ConstructorParameters<typeof StageBench>[0] = {}): StageBench {
  const made = new StageBench(options);
  benches.push(made);
  return made;
}

const doc = (layers: unknown[], camera: Record<string, unknown> = { mode: "fly" }) => ({
  format: "sonara.visualizer.preset",
  version: 1,
  meta: { name: "Space" },
  accessibility: { flashing: "mild", motion: "medium" },
  scene: { layers, camera },
});

/** A cover of its own: a canvas the 2D renderer can draw and WebGL can upload. */
function cover(): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 64;
  return canvas;
}

const VARIANTS: { name: string; layers: unknown[]; camera?: Record<string, unknown> }[] = [
  ...["lines", "land", "points"].map((style) => ({ name: `terrain as ${style}`, layers: [{ id: "t", type: "terrain", params: { style, water: 0.5 } }] })),
  { name: "city in the rain", layers: [{ id: "c", type: "city", params: { rain: 1, traffic: 1 } }] },
  ...["noise", "bands", "cover"].flatMap((texture) =>
    ["round", "hexagon", "square"].map((shape) => ({ name: `tunnel of ${texture}, ${shape}`, layers: [{ id: "u", type: "tunnel", params: { texture, shape, twist: 0.8 } }] })),
  ),
  ...["sphere", "box", "torus", "prism", "star"].flatMap((shape) =>
    ["single", "ring", "sphere", "helix", "grid"].map((arrangement) => ({
      name: `${shape} ${arrangement}`,
      layers: [{ id: "o", type: "objects", params: { shape, arrangement, middle: true, count: 24 } }],
      camera: { mode: "orbit" },
    })),
  ),
  ...["matte", "glossy", "metal", "glass", "glow"].map((material) => ({
    name: `${material} solids with the cover and a floor`,
    layers: [{ id: "o", type: "objects", params: { material, cover: true, floor: true, react: "waveform" } }],
    camera: { mode: "dolly" },
  })),
  ...["field", "sphere", "disc", "fountain"].map((shape) => ({ name: `particles: ${shape}`, layers: [{ id: "p", type: "particles3d", params: { shape, count: 60000 } }], camera: { mode: "curve" } })),
  {
    name: "all of them at once",
    layers: [
      { id: "t", type: "terrain" },
      { id: "c", type: "city", blend: "add" },
      { id: "u", type: "tunnel", blend: "screen" },
      { id: "o", type: "objects" },
      { id: "p", type: "particles3d" },
    ],
  },
];

describe("3D layers", () => {
  for (const { name, layers, camera } of VARIANTS)
    for (const backend of ["webgl2", "canvas2d"] as Backend[])
      it(`${name} runs 100 frames with ${backend} and leaves nothing behind`, async () => {
        const b = bench({ backend, quality: "high", media: { artwork: cover() } });
        const result = await b.stage.show(doc(layers, camera));
        expect(result).toMatchObject({ shown: true, problems: [] });
        expect(b.stage.status).toMatchObject({ state: "running", backend });
        b.frames(100);
        expect(b.stage.status.problems).toEqual([]);
        // Without the cover, smaller, another quality.
        b.stage.setMedia({ artwork: null });
        b.resize(360, 640);
        b.stage.setQuality("battery");
        b.frames(10);
        expect(b.stage.status.problems).toEqual([]);
        expect(b.stage.status.state).toBe("running");
        if (backend === "webgl2") expect(canvases.gl[0].draws).toBeGreaterThan(100);
        b.stage.dispose();
        for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
        expect(b.asked).toBe(0);
      });

  it("cleans what a preset says about them", () => {
    const { doc: clean, notes } = normalize(
      doc(
        [
          { id: "o", type: "objects", params: { count: 9999, shape: "teapot", size: -3 } },
          { id: "p", type: "particles3d", params: { count: 1e9, brightness: "lots" } },
          { id: "t", type: "terrain", params: { style: "<b>", speed: 40 } },
        ],
        { mode: "spin", fov: 400, shake: 9, tilt: -90, look: "yes" },
      ),
    );
    const [objects, particles, terrain] = clean!.scene.layers;
    expect(objects.params).toMatchObject({ count: 200, shape: "sphere", size: 0.2 });
    expect(particles.params).toMatchObject({ count: 60000, brightness: 1 });
    expect(terrain.params).toMatchObject({ style: "lines", speed: 3 });
    expect(clean!.scene.camera).toMatchObject({ mode: "still", tilt: -45 });
    expect((clean!.scene.camera!.fov as number) <= 120).toBe(true);
    expect(notes.length).toBeGreaterThan(0);
  });
});

/** A 2D layer that keeps what it was told about space. */
function watcher() {
  const seen: { spaces: (Space | undefined)[]; eyes: number[][] } = { spaces: [], eyes: [] };
  const entry: LayerEntry = {
    spec: { type: "watcher", label: "Watcher", help: "For tests", group: "shapes", backends: ["webgl2", "canvas2d"], flashing: "none", motion: "low", cost: 1, coverage: 1, rebuild: [], params: [] } as unknown as LayerSpec,
    needs: () => ({}),
    load: () =>
      Promise.resolve({
        create: () => ({
          update: (ctx: UpdateContext) => {
            seen.spaces.push(ctx.space);
            if (ctx.space) seen.eyes.push([...ctx.space.eye]);
          },
          draw2d: () => undefined,
          dispose: () => undefined,
        }),
      }),
  };
  const lookup: Lookup = { ...CATALOG, layer: (type) => (type === "watcher" ? entry : CATALOG.layer(type)) };
  return { seen, lookup };
}

const travelled = (eyes: number[][]) => eyes.slice(1).reduce((sum, eye, i) => sum + Math.hypot(eye[0] - eyes[i][0], eye[1] - eyes[i][1], eye[2] - eyes[i][2]), 0);

describe("space for other layers", () => {
  it("is there only when a 3D layer is", async () => {
    const flat = watcher();
    const b = bench({ lookup: flat.lookup });
    await b.stage.show(doc([{ id: "w", type: "watcher" }]));
    b.frames(10);
    expect(flat.seen.spaces.length).toBeGreaterThan(5);
    expect(flat.seen.spaces.every((space) => space === undefined)).toBe(true);

    const deep = watcher();
    const d = bench({ lookup: deep.lookup });
    await d.stage.show(doc([{ id: "t", type: "terrain" }, { id: "w", type: "watcher" }]));
    d.frames(10);
    const space = deep.seen.spaces.at(-1)!;
    expect(space).toBeDefined();
    expect(space.fov).toBeGreaterThan(10);
    const out = new Float32Array(16);
    space.plane(out, { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 });
    expect(out.every(Number.isFinite)).toBe(true);
  });

  it("keeps the camera nearly still with reduced motion", async () => {
    const free = watcher();
    const b = bench({ lookup: free.lookup });
    await b.stage.show(doc([{ id: "t", type: "terrain" }, { id: "w", type: "watcher" }], { mode: "fly", speed: 1, shake: 0.5, sway: 1 }));
    b.frames(120);
    const calm = watcher();
    const c = bench({ lookup: calm.lookup, safety: { ...DEFAULT_SAFETY, motion: "reduced" } });
    await c.stage.show(doc([{ id: "t", type: "terrain" }, { id: "w", type: "watcher" }], { mode: "fly", speed: 1, shake: 0.5, sway: 1 }));
    c.frames(120);
    expect(travelled(free.seen.eyes)).toBeGreaterThan(5);
    expect(travelled(calm.seen.eyes)).toBeLessThan(travelled(free.seen.eyes) * 0.05);
  });
});
