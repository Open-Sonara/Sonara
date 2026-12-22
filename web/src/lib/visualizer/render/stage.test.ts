import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BUILTIN, loadBuiltin } from "../presets/index";
import { CATALOG } from "../scene/catalog";
import { controlsIn } from "../scene/controls";
import { targetIn } from "../scene/live";
import type { LayerEntry, LayerSpec } from "../scene/definitions";
import type { Lookup } from "../scene/live";
import { number } from "../scene/schema";
import type { Backend } from "../scene/types";
import { SceneRun } from "./run";
import { DEFAULT_SAFETY } from "./safety";
import { fakeCanvases, StageBench, type FakeCanvases } from "./testing";
import type { LayerInstance, UpdateContext } from "./types";

let canvases: FakeCanvases;
let benches: StageBench[] = [];

beforeEach(() => {
  canvases = fakeCanvases();
});
afterEach(() => {
  for (const bench of benches) bench.stage.dispose();
  benches = [];
  // Every draw had the frame's numbers bound: a driver refuses one without (and Chromium says so in the console).
  for (const { unbound } of canvases.gl) expect(unbound).toBe(0);
  canvases.restore();
  vi.useRealTimers();
});

function bench(options: ConstructorParameters<typeof StageBench>[0] = {}): StageBench {
  const made = new StageBench(options);
  benches.push(made);
  return made;
}

/** A layer that notes what happens to it. */
function probe(over: Partial<LayerInstance> & { onUpdate?(ctx: UpdateContext): void; motion?: "low" | "high" } = {}) {
  const seen = { made: 0, updates: 0, draws: 0, disposed: 0, last: null as { dt: number; time: number; motion: number; bass: number } | null };
  const PARAMS = [number("size", "Size", 0.5, 0, 1), number("fixed", "Fixed", 0.5, 0, 1, { animatable: false })] as const;
  const entry: LayerEntry = {
    spec: { type: "probe", label: "Probe", help: "For tests", group: "shapes", backends: ["webgl2", "canvas2d"], flashing: "none", motion: over.motion ?? "low", cost: 1, coverage: 1, rebuild: ["fixed"], params: PARAMS } as unknown as LayerSpec,
    needs: () => ({ levels: true }),
    load: () =>
      Promise.resolve({
        create: () => {
          seen.made += 1;
          return {
            update: (ctx: UpdateContext) => {
              seen.updates += 1;
              seen.last = { dt: ctx.dt, time: ctx.time, motion: ctx.motion, bass: ctx.frame.bass };
              over.onUpdate?.(ctx);
            },
            draw2d: over.draw2d ?? (() => void (seen.draws += 1)),
            dispose: () => void (seen.disposed += 1),
          };
        },
      }),
  };
  const lookup: Lookup = { ...CATALOG, layer: (type) => (type === "probe" ? entry : CATALOG.layer(type)) };
  return { seen, lookup };
}

const doc = (layers: unknown[], more: Record<string, unknown> = {}) => ({ format: "sonara.visualizer.preset", version: 1, meta: { name: "Test" }, scene: { layers, ...more } });
const PROBE = { id: "p", type: "probe" };

describe("every built-in preset", () => {
  for (const { id } of BUILTIN)
    for (const backend of ["webgl2", "canvas2d", "lite"] as Backend[])
      it(`${id} runs 100 frames with ${backend} and leaves nothing behind`, async () => {
        const b = bench({ backend, quality: "high" });
        const result = await b.stage.show(await loadBuiltin(id));
        expect(result).toMatchObject({ shown: true, notes: [], problems: [] });
        expect(b.stage.status).toMatchObject({ state: "running", backend });
        b.frames(100);
        expect(b.stage.status.problems).toEqual([]);
        expect(b.stage.status.state).toBe("running");
        if (backend === "webgl2") expect(canvases.gl[0].draws).toBeGreaterThan(100);
        // Another size, another quality, and both once more.
        b.resize(1000, 300);
        b.stage.setQuality("low");
        b.frames(5);
        b.stage.dispose();
        for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
        expect(b.asked).toBe(0);
        expect(b.container.childNodes).toHaveLength(0);
        expect(b.hub.needs).toBeNull();
      });

  it("offers only the controls that change what is drawn", async () => {
    for (const { id } of BUILTIN) {
      const doc = (await loadBuiltin(id))!;
      const all = doc.controls.map((control) => control.id);
      const gl = bench({ backend: "webgl2" });
      await gl.stage.show(doc);
      expect(gl.stage.controls).toEqual(all);
      gl.stage.dispose();
      const flat = bench({ backend: "canvas2d" });
      await flat.stage.show(doc);
      // Without WebGL 2: the controls that move something of the scene drawn then, which may be the simpler one.
      expect(flat.stage.controls).toEqual(controlsIn(doc.controls, SceneRun.sceneFor(doc, "canvas2d", CATALOG), CATALOG));
      if (doc.fallback && SceneRun.sceneFor(doc, "canvas2d", CATALOG) === doc.fallback)
        for (const control of doc.controls)
          expect(flat.stage.controls.includes(control.id)).toBe(control.targets.some((t) => targetIn(doc.fallback!, t.path, CATALOG) !== null));
      flat.stage.dispose();
      const lite = bench({ backend: "lite" });
      await lite.stage.show(doc);
      expect(lite.stage.controls).toEqual([]);
      lite.stage.dispose();
    }
  });

  it("changes from one to the next without leaving anything", async () => {
    const b = bench();
    const docs = await Promise.all(BUILTIN.map((entry) => loadBuiltin(entry.id)));
    const round = async () => {
      for (const preset of docs) {
        await b.stage.show(preset, { transition: { type: "crossfade", duration: 0.5 } });
        b.frames(12);
      }
      b.frames(60);
      return b.stage.stats().objects;
    };
    // The second time round nothing more is left than the first: what stays is the last preset's and the stage's own.
    const first = await round();
    expect(await round()).toBeLessThanOrEqual(first);
    expect(first).toBeLessThan(150);
    b.stage.dispose();
    expect([...canvases.gl[0].alive]).toEqual([]);
  });
});

describe("the stage", () => {
  it("binds the frame's numbers for the last pass also when no layer draws (a driver refuses the draw otherwise)", async () => {
    const b = bench({ backend: "webgl2" });
    await b.stage.show(doc([{ id: "g", type: "gradient", opacity: 0 }]));
    b.frames(5);
    expect(canvases.gl[0].draws).toBeGreaterThan(0);
    expect(canvases.gl[0].unbound).toBe(0);
  });

  it("keeps what is on screen when a preset can't be shown, and says why", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]), { ref: "a" });
    b.frames(5);
    expect((await b.stage.show({ format: "something else" })).error?.code).toBe("wrong_format");
    expect((await b.stage.show(null)).shown).toBe(false);
    b.frames(5);
    expect(seen.updates).toBe(10);
    expect(b.stage.status).toMatchObject({ state: "running", ref: "a" });
  });

  it("shows the last of several presets asked for at once", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    const results = await Promise.all([1, 2, 3].map((n) => b.stage.show(doc([PROBE], { background: { color: `#00000${n}` } }), { ref: String(n) })));
    expect(results.map((r) => r.shown)).toEqual([false, false, true]);
    expect(results[0].superseded).toBe(true);
    expect(b.stage.status.ref).toBe("3");
    expect(seen.made - seen.disposed).toBe(1);
  });

  it("changes values without a restart, and starts a layer again only when it has to", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    expect(b.stage.set("layers.p.params.size", 0.9)).toBe(true);
    expect(b.stage.set("layers.p.params.nothing", 1)).toBe(false);
    expect(b.stage.document?.scene.layers[0].params.size).toBe(0.9);
    await b.stage.update(doc([PROBE, { id: "g", type: "gradient" }]));
    expect(seen).toMatchObject({ made: 1, disposed: 0 });
    b.stage.set("layers.p.params.fixed", 0.1);
    await vi.waitFor(() => expect(seen).toMatchObject({ made: 2, disposed: 1 }));
    b.frames(3);
    expect(b.stage.status.state).toBe("running");
  });

  it("keeps moving while somebody drags a control", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.frames(30);
    const { time } = seen.last!;
    for (let i = 0; i < 60; i += 1) {
      b.stage.set("layers.p.params.size", i / 60);
      b.frames(1);
    }
    expect(seen.last!.time - time).toBeGreaterThan(0.95);
  });

  it("takes a broken layer out and goes on with the others", async () => {
    const { lookup } = probe({
      onUpdate: () => {
        throw new Error("secret detail");
      },
    });
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE, { id: "g", type: "gradient" }]));
    b.frames(5);
    expect(b.stage.status.problems).toEqual([{ code: "layer_failed", path: "layers.p", message: "“Probe” stopped with an error and was left out." }]);
    expect(b.stage.status.state).toBe("running");
  });

  it("shows the lightweight picture when all layers fail", async () => {
    const { lookup } = probe({
      onUpdate: () => {
        throw new Error("no");
      },
    });
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.frames(3);
    await vi.waitFor(() => expect(b.stage.status).toMatchObject({ state: "stopped", backend: "lite" }));
    b.frames(3);
    // The next one starts normally again.
    expect((await b.stage.show(await loadBuiltin("minimal"))).shown).toBe(true);
    expect(b.stage.status).toMatchObject({ state: "running", backend: "webgl2" });
  });

  it("stops a preset that is far too slow, and remembers it", async () => {
    const { lookup } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]), { ref: "preset:slow" });
    b.frames(30, 600);
    await vi.waitFor(() => expect(b.stage.status.state).toBe("stopped"));
    expect(b.store.values.get("sonara.visualizer.strikes")).toContain("preset:slow");
  });

  it("reports mistakes in shader code by line and doesn't touch the picture", async () => {
    canvases.restore();
    canvases = fakeCanvases({ refuse: "broken_here" });
    const b = bench();
    await b.stage.show(await loadBuiltin("minimal"), { ref: "before" });
    const result = await b.stage.show(doc([{ id: "s", type: "shader", params: { code: "vec4 draw(vec2 uv) { return vec4(broken_here); }" } }]));
    expect(result).toMatchObject({ shown: false, error: { code: "nothing_to_show" }, problems: [{ code: "shader", path: "layers.s", lines: [{ line: 1 }] }] });
    expect(b.stage.status).toMatchObject({ state: "running", ref: "before" });
  });

  it("falls back when WebGL isn't there, and says what is missing", async () => {
    canvases.restore();
    canvases = fakeCanvases({ without: ["webgl2"] });
    const b = bench();
    const { shown, problems } = await b.stage.show(doc([{ id: "s", type: "shader" }, { id: "g", type: "gradient" }]));
    expect(shown).toBe(true);
    expect(b.stage.status.backend).toBe("canvas2d");
    expect(problems.map((p) => p.code)).toEqual(["layer_left_out"]);
  });

  it("starts again after the graphics context was lost, and without WebGL when it happens twice", async () => {
    const b = bench();
    await b.stage.show(await loadBuiltin("aurora"), { ref: "builtin:aurora" });
    b.frames(3);
    const lose = () => {
      const canvas = b.stage.element!;
      canvases.gl.at(-1)!.lost = true;
      canvas.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
      canvas.dispatchEvent(new Event("webglcontextrestored"));
    };
    const first = b.stage.element;
    lose();
    await vi.waitFor(() => expect(b.stage.element !== first && b.stage.status.state === "running").toBe(true));
    expect(b.stage.status).toMatchObject({ backend: "webgl2", ref: "builtin:aurora" });
    b.frames(3);
    lose();
    await vi.waitFor(() => expect(b.stage.status).toMatchObject({ backend: "canvas2d", state: "running" }));
    b.frames(3);
  });

  it("shows the lightweight picture when a preset can't do without WebGL", async () => {
    const b = bench();
    await b.stage.show(doc([{ id: "s", type: "shader" }]), { ref: "preset:code" });
    b.frames(2);
    await b.stage.setBackend("canvas2d");
    expect(b.stage.status).toMatchObject({ state: "stopped", backend: "lite", ref: "preset:code", reason: "“Shader” needs WebGL 2 and was left out." });
    await b.stage.setBackend("auto");
    expect(b.stage.status).toMatchObject({ state: "running", backend: "webgl2", ref: "preset:code" });
  });

  it("works without float textures", async () => {
    canvases.restore();
    canvases = fakeCanvases({ noFloat: true });
    const b = bench();
    expect((await b.stage.show(await loadBuiltin("aurora"))).shown).toBe(true);
    b.frames(10);
    expect(b.stage.status.problems).toEqual([]);
  });

  it("moves into another element without starting again", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    const other = document.createElement("div");
    b.stage.attach(other);
    expect(other.contains(b.stage.element)).toBe(true);
    expect(b.container.childNodes).toHaveLength(0);
    b.frames(3);
    b.stage.attach(null);
    const { updates } = seen;
    b.frames(5);
    expect(seen).toMatchObject({ updates, made: 1 });
    expect(b.hub.needs).toBeNull();
  });

  it("makes a picture of any size", async () => {
    const b = bench();
    await b.stage.show(await loadBuiltin("aurora"));
    b.frames(3);
    await expect(b.stage.capture({ width: 20_000, height: 10 })).rejects.toThrow();
    // jsdom has no encoder; getting there means the pixels were read.
    await b.stage.capture({ width: 1920, height: 1080, transparent: true }).catch(() => undefined);
    b.frames(3);
    expect(b.stage.stats()).toMatchObject({ width: 640, height: 360 });
    const drawn = async (without?: string[]) => {
      const before = canvases.gl.at(-1)!.draws;
      await b.stage.capture({ width: 320, height: 180, without }).catch(() => undefined);
      return canvases.gl.at(-1)!.draws - before;
    };
    // Without its only layer there is less to draw.
    expect(await drawn(["aurora"])).toBeLessThan(await drawn(["lyrics", "video"]));
    expect(await drawn(["shader"])).toBe(await drawn(["aurora"]));
    expect(b.stage.status.problems).toEqual([]);
  });
});

describe("when nothing is to do", () => {
  it("does nothing while the page is hidden, except for the analysis when somebody needs it", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.frames(3);
    b.hide(true);
    expect(b.asked).toBe(0);
    expect(b.hub.needs).toBeNull();
    b.hide(false);
    b.frames(3);
    expect(seen.updates).toBe(6);

    const feeding = bench({ lookup, keepAlive: true });
    await feeding.stage.show(doc([PROBE]));
    feeding.frames(3);
    const { updates } = seen;
    feeding.hide(true);
    feeding.frames(3);
    expect(feeding.hub.needs).not.toBeNull();
    expect(seen.updates).toBe(updates);
  });

  it("comes to rest after a pause and goes on with the music", async () => {
    vi.useFakeTimers();
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.frames(30);
    b.clock.isPlaying = false;
    b.frames(400);
    expect(b.asked).toBe(0);
    expect(b.stage.status.state).toBe("paused");
    expect(seen.last?.dt).toBe(0);
    const { updates } = seen;
    vi.advanceTimersByTime(3000);
    expect(b.asked).toBe(0);
    b.clock.isPlaying = true;
    vi.advanceTimersByTime(500);
    expect(b.asked).toBe(1);
    b.frames(5);
    expect(seen.updates).toBe(updates + 5);
    expect(b.stage.status.state).toBe("running");
  });

  it("draws again when somebody edits while paused", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.clock.isPlaying = false;
    b.frames(400);
    const { draws } = seen;
    b.stage.set("layers.p.params.size", 1);
    b.frames(1);
    expect(seen.draws).toBeGreaterThan(draws);
    b.frames(400);
    expect(b.asked).toBe(0);
  });

  it("stays still while it isn't in view", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup });
    await b.stage.show(doc([PROBE]));
    b.frames(2);
    b.view(false);
    b.frames(5);
    expect(seen.updates).toBe(2);
    b.view(true);
    b.frames(2);
    expect(seen.updates).toBe(4);
  });
});

describe("what the person allows", () => {
  it("slows everything down with reduced motion, and lets a wild preset stand still", async () => {
    const calm = { ...DEFAULT_SAFETY, motion: "reduced" as const };
    const { lookup, seen } = probe();
    const b = bench({ lookup, safety: calm });
    await b.stage.show(doc([PROBE]));
    b.frames(60);
    expect(seen.last!.motion).toBeLessThan(0.3);
    expect(seen.last!.dt).toBeLessThan(1 / 60 / 2);

    const wild = probe({ motion: "high" });
    const w = bench({ lookup: wild.lookup, safety: calm });
    await w.stage.show(doc([PROBE]));
    const { time } = (w.frames(1), wild.seen.last!);
    w.frames(300);
    expect(wild.seen.last!.time).toBe(time);
    expect(w.stage.status.state).toBe("still");
    expect(w.asked).toBe(0);
    // Allowed again, and taken back.
    w.stage.setSafety(DEFAULT_SAFETY);
    w.frames(30);
    expect(w.stage.status.state).toBe("running");
    expect(wild.seen.last!.time).toBeGreaterThan(time);
    w.stage.setSafety(calm);
    w.frames(300);
    expect(w.stage.status.state).toBe("still");
    // Chosen on purpose: slowly.
    await w.stage.show(doc([PROBE]), { deliberate: true });
    w.frames(90);
    expect(w.stage.status.state).toBe("running");
  });

  it("turns down what the music does with the intensity", async () => {
    const { lookup, seen } = probe();
    const b = bench({ lookup, safety: { ...DEFAULT_SAFETY, intensity: 0 } });
    await b.stage.show(doc([PROBE]));
    b.frames(60);
    expect(seen.last!.bass).toBe(0);
    b.stage.setSafety(DEFAULT_SAFETY);
    b.frames(30);
    expect(seen.last!.bass).toBeGreaterThan(0.05);
  });
});
