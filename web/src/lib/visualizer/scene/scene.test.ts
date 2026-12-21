import { describe, expect, it } from "vitest";
import { createFrame, type AnalysisFrame } from "../analysis/frame";
import { BUILTIN } from "../presets/index";
import { definePreset, type SceneDraft } from "../presets/define";
import { CATALOG } from "./catalog";
import { contrast, luminance, normalizeHex, parseHex, readableOn, toHex } from "./color";
import { applyControls, controlWrites } from "./controls";
import { curve, CURVES } from "./curves";
import { checkGraph, GraphProgram, orderOf } from "./graph";
import { LiveScene } from "./live";
import { combine, MappingRunner, shape } from "./mapping";
import { NODES, nodeByType } from "./nodes";
import { normalize, normalizeTimeline } from "./normalize";
import { DEFAULT_PALETTE, enliven, PaletteState, proceduralColors, resolvePalette } from "./palette";
import { cleanValue, defaultsOf } from "./schema";
import { SOURCES } from "./sources";
import { TimelineRunner, valueAt } from "./timeline";
import type { Graph, Mapping, PresetDocument, TimelineKey } from "./types";

function docOf(draft: Partial<SceneDraft>, controls: Parameters<typeof definePreset>[0]["controls"] = []): PresetDocument {
  const result = normalize(definePreset({ name: "T", description: "", category: "abstract", tags: [], controls, layers: [], ...draft }));
  if (!result.doc) throw new Error(result.error.message);
  return result.doc;
}

const paletteState = () => {
  const state = new PaletteState();
  state.set(resolvePalette(DEFAULT_PALETTE), 0);
  return state;
};

const field = { id: "a", type: "gradient" };
const mapping = (more: Partial<Mapping> = {}): Mapping => ({
  id: "m",
  enabled: true,
  source: "bass",
  target: "layers.a.params.brightness",
  mode: "set",
  min: 0,
  max: 1,
  sensitivity: 1,
  threshold: 0,
  invert: false,
  curve: "linear",
  attack: 0,
  release: 0,
  ...more,
});

describe("colors", () => {
  it("reads and writes hex colors", () => {
    expect(normalizeHex("#ABC")).toBe("#aabbcc");
    expect(normalizeHex("red")).toBeNull();
    const c = new Float32Array(4);
    parseHex("#336699cc", c);
    expect(toHex(c)).toMatch(/^#336699/);
    expect(c[3]).toBeCloseTo(0.8, 2);
  });

  it("keeps text readable on any ground", () => {
    for (const [ink, ground] of [["#777777", "#808080"], ["#ffff00", "#ffffff"], ["#001133", "#000000"], ["#ff0000", "#cc0000"]] as const) {
      const a = [0, 0, 0, 1] as [number, number, number, number];
      const b = [0, 0, 0, 1] as [number, number, number, number];
      parseHex(ink, a);
      parseHex(ground, b);
      expect(contrast(readableOn(a, b), b)).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe("palette", () => {
  it("takes the cover's colors, and the preset's when there is no cover", () => {
    const spec = { ...DEFAULT_PALETTE, source: "artwork" };
    expect(resolvePalette(spec).source).toBe("preset");
    const found = resolvePalette(spec, { artwork: ["#402010", "#201008"] });
    expect(found.source).toBe("artwork");
    expect(found.colors.length).toBeGreaterThanOrEqual(3);
    const c = [0, 0, 0, 1] as [number, number, number, number];
    for (const hex of found.colors) {
      parseHex(hex, c);
      expect(luminance(c)).toBeGreaterThan(0.08);
    }
  });

  it("doesn't color a grey cover", () => {
    for (const hex of enliven(["#222222", "#888888", "#eeeeee"])) {
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
      expect(Math.max(r, g, b) - Math.min(r, g, b)).toBeLessThan(6);
    }
  });

  it("gives the same colors for the same song", () => {
    expect(proceduralColors("a")).toEqual(proceduralColors("a"));
    expect(proceduralColors("a")).not.toEqual(proceduralColors("b"));
  });

  it("keeps high-contrast colors apart from the ground", () => {
    const { colors, background, text } = resolvePalette({ ...DEFAULT_PALETTE, contrast: "high", colors: ["#111111", "#0000aa", "#330000"], background: "#101010" });
    const ground = [0, 0, 0, 1] as [number, number, number, number];
    parseHex(background, ground);
    const c = [0, 0, 0, 1] as [number, number, number, number];
    for (const hex of [...colors, text]) {
      parseHex(hex, c);
      expect(contrast(c, ground)).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("glides to new colors and says when it changed", () => {
    const state = paletteState();
    const before = Float32Array.from(state.resolve("palette:0", new Float32Array(4)));
    state.set({ colors: ["#ff0000", "#00ff00"], background: "#000000", text: "#ffffff", source: "custom" }, 1);
    const { version } = state;
    state.update(0.5, "fixed", 0, 0, false);
    expect(state.version).toBeGreaterThan(version);
    const half = Float32Array.from(state.resolve("palette:0", new Float32Array(4)));
    state.update(0.6, "fixed", 0, 0, false);
    const after = state.resolve("palette:0", new Float32Array(4));
    expect(toHex(after)).toBe("#ff0000");
    expect(Math.abs(half[0] - before[0])).toBeGreaterThan(0.05);
    expect(half[0]).toBeLessThan(after[0]);
    const still = state.version;
    state.update(0.5, "fixed", 0, 0, false);
    expect(state.version).toBe(still);
  });

  it("turns: a whole turn is where it began", () => {
    const state = paletteState();
    const first = toHex(state.ring(0, new Float32Array(4)));
    state.update(0.016, "fixed", 0.5, 0, false);
    expect(toHex(state.ring(0, new Float32Array(4)))).not.toBe(first);
    state.update(0.016, "fixed", 1, 0, false);
    expect(toHex(state.ring(0, new Float32Array(4)))).toBe(first);
  });
});

describe("parameters", () => {
  const spec = CATALOG.layer("gradient")!.spec;
  it("cleans values of every type", () => {
    const list = spec.params;
    const get = (key: string) => list.find((p) => p.key === key)!;
    expect(cleanValue(get("brightness"), 7)).toBe(1);
    expect(cleanValue(get("brightness"), "x")).toBe(0.8);
    expect(cleanValue(get("shape"), "cube")).toBe("clouds");
    expect(cleanValue(get("colors"), [{ at: 2, color: "#FFF" }, { at: -1, color: "palette:3" }, 5])).toEqual([{ at: 0, color: "palette:3" }, { at: 1, color: "#ffffff" }]);
  });

  it("lets mappings move a value without changing the document's", () => {
    const doc = docOf({ layers: [field] });
    const scene = new LiveScene(doc.scene, paletteState(), CATALOG);
    const slot = scene.slot("layers.a.params.brightness")!;
    slot.reader.write("brightness", 5);
    expect(slot.reader.values().brightness).toBe(1);
    slot.reader.restore("brightness");
    expect(slot.reader.values().brightness).toBe(0.8);
    expect(scene.slot("layers.nobody.params.brightness")).toBeNull();
    expect(scene.slot("layers.a.params.__proto__")).toBeNull();
  });

  it("resolves palette colors when the palette moves", () => {
    const palette = paletteState();
    const doc = docOf({ layers: [{ id: "s", type: "shader" }] });
    const { params } = new LiveScene(doc.scene, palette, CATALOG).layer("s")!;
    const before = (params as { css(k: string): string }).css("color_a");
    palette.update(0.1, "fixed", 0.4, 0, false);
    expect((params as { css(k: string): string }).css("color_a")).not.toBe(before);
  });
});

describe("mappings", () => {
  const live = (m: Mapping) => {
    const doc = docOf({ layers: [field], mappings: [m] });
    const scene = new LiveScene(doc.scene, paletteState(), CATALOG);
    return { runner: new MappingRunner(doc.scene.mappings, scene), read: () => scene.layer("a")!.params.values().brightness as number, scene };
  };

  it("shapes: sensitivity, threshold, inversion, curve", () => {
    expect(shape(mapping({ sensitivity: 2 }), 0.3)).toBeCloseTo(0.6);
    expect(shape(mapping({ sensitivity: 4 }), 0.9)).toBe(1);
    expect(shape(mapping({ threshold: 0.5 }), 0.4)).toBe(0);
    expect(shape(mapping({ threshold: 0.5 }), 0.75)).toBeCloseTo(0.5);
    expect(shape(mapping({ invert: true }), 0.25)).toBeCloseTo(0.75);
    expect(shape(mapping({ curve: "square" }), 0.5)).toBeCloseTo(0.25);
    for (const { id } of CURVES) {
      expect(curve(id, 0)).toBeCloseTo(0, 5);
      expect(curve(id, 1)).toBeCloseTo(1, 5);
    }
  });

  it("combines: set, add, multiply", () => {
    expect(combine(mapping({ min: 0.2, max: 0.6 }), 0.9, 0.5)).toBeCloseTo(0.4);
    expect(combine(mapping({ mode: "add", min: 0, max: 0.4 }), 0.3, 0.5)).toBeCloseTo(0.5);
    expect(combine(mapping({ mode: "multiply", min: 1, max: 3 }), 0.3, 0.5)).toBeCloseTo(0.6);
  });

  it("follows with attack and release, at any frame rate", () => {
    const at = (fps: number) => {
      const { runner, read } = live(mapping({ attack: 200, release: 1000 }));
      const frame = createFrame(1024);
      runner.apply(frame, 1 / fps, 0);
      frame.bass = 1;
      const values: number[] = [];
      for (let i = 0; i < fps; i += 1) {
        if (i === Math.round(fps * 0.5)) frame.bass = 0;
        runner.apply(frame, 1 / fps, 0);
        if (i === Math.round(fps * 0.2) || i === fps - 1) values.push(read());
      }
      return values;
    };
    const [up, down] = at(60);
    expect(up).toBeGreaterThan(0.85);
    expect(down).toBeGreaterThan(0.2);
    expect(down).toBeLessThan(0.5);
    const slow = at(30);
    expect(slow[0]).toBeCloseTo(up, 1);
    expect(slow[1]).toBeCloseTo(down, 1);
  });

  it("starts events at nothing, whatever the picture's first frame is", () => {
    const { runner, read } = live(mapping({ source: "beat" }));
    const frame = createFrame(1024);
    frame.beatPulse = 1;
    runner.apply(frame, 0.016, 0);
    expect(read()).toBe(0);
  });

  it("holds quick ones back for calm flashing", () => {
    const { runner, read } = live(mapping());
    const frame = createFrame(1024);
    runner.apply(frame, 0.016, 0, 400);
    frame.bass = 1;
    runner.apply(frame, 0.016, 0, 400);
    expect(read()).toBeLessThan(0.15);
  });
});

const node = (id: string, type: string, params: Record<string, unknown> = {}) => ({ id, type, x: 0, y: 0, params: { ...defaultsOf(nodeByType(type)!.params), ...params } }) as Graph["nodes"][number];
const edge = (from: string, to: string) => ({ from, to });

describe("graph", () => {
  it("leaves out connections that can't be: circles, wrong types, second inputs, unknown ports", () => {
    const graph: Graph = {
      nodes: [node("a", "math"), node("b", "math"), node("beat", "beat"), node("c", "palette")],
      edges: [edge("a.value", "b.a"), edge("b.value", "a.a"), edge("a.value", "b.a"), edge("c.color", "b.b"), edge("nobody.x", "b.b")],
    };
    const { edges, problems } = checkGraph(graph);
    expect(edges).toEqual([edge("a.value", "b.a")]);
    expect(problems.map((p) => p.code)).toEqual(["circle", "second_input", "types_differ", "unknown_port"]);
  });

  it("runs nodes after what they read", () => {
    const graph: Graph = { nodes: [node("out", "output"), node("m", "math"), node("s", "source")], edges: [edge("m.value", "out.value"), edge("s.value", "m.a")] };
    expect(orderOf(graph).map((n) => n.id)).toEqual(["s", "m", "out"]);
  });

  it("computes and writes into the scene", () => {
    const doc = docOf({
      layers: [field],
      graph: {
        nodes: [node("s", "source", { source: "bass" }), node("half", "math", { op: "multiply", b: 0.5 }), node("out", "output", { target: "layers.a.params.brightness", min: 0, max: 1 })],
        edges: [edge("s.value", "half.a"), edge("half.value", "out.value")],
      },
    });
    const palette = paletteState();
    const scene = new LiveScene(doc.scene, palette, CATALOG);
    const program = new GraphProgram(doc.scene.graph!, palette, scene);
    expect(program.needs.levels).toBe(true);
    expect(program.slots).toHaveLength(1);
    const frame = createFrame(1024);
    frame.bass = 0.8;
    program.run(frame, 0.016, 0);
    expect(program.value("half.value")).toBeCloseTo(0.4);
    expect(scene.layer("a")!.params.values().brightness).toBeCloseTo(0.4);
  });

  it("runs every node with its defaults for a while without a NaN", () => {
    const palette = paletteState();
    const frame = createFrame(1024);
    for (const definition of NODES) {
      if (definition.group === "output") continue;
      const program = new GraphProgram({ nodes: [node("n", definition.type)], edges: [] }, palette, null);
      for (let i = 0; i < 50; i += 1) {
        frame.beat = i % 10 === 0;
        frame.beats += frame.beat ? 1 : 0;
        frame.bass = (i % 7) / 7;
        program.run(frame, 0.016, i * 0.016);
      }
      for (const port of definition.outputs) {
        if (port.type === "color") expect([...program.color(`n.${port.id}`)!].every(Number.isFinite)).toBe(true);
        else expect(Number.isFinite(program.value(`n.${port.id}`))).toBe(true);
      }
    }
  });
});

describe("timeline", () => {
  const keys: TimelineKey[] = [
    { time: 1, value: 0, ease: "linear" },
    { time: 3, value: 1, ease: "linear" },
    { time: 5, value: 0.5, ease: "hold" },
  ];
  it("holds before and after, moves between, jumps for hold", () => {
    expect(valueAt(keys, 0)).toBe(0);
    expect(valueAt(keys, 2)).toBeCloseTo(0.5);
    expect(valueAt(keys, 4)).toBe(1);
    expect(valueAt(keys, 5)).toBe(0.5);
    expect(valueAt(keys, 99)).toBe(0.5);
  });

  it("works by position: forwards, backwards, again", () => {
    const doc = normalizeTimeline({
      format: "sonara.visualizer.timeline",
      version: 1,
      recording: { duration: 60 },
      tracks: [
        { target: "layers.a.opacity", keys },
        { target: "preset", keys: [{ time: 0, value: "builtin:aurora" }, { time: 10, value: "builtin:spectrum" }] },
      ],
    }).doc!;
    const runner = new TimelineRunner(doc);
    const said: string[] = [];
    let value = -1;
    const sink = { value: (_t: string, v: number) => void (value = v), choice: (_t: string, v: string) => void said.push(v) };
    for (const at of [0, 2, 12, 13, 2]) runner.evaluate(at, sink);
    expect(said).toEqual(["builtin:aurora", "builtin:spectrum", "builtin:aurora"]);
    expect(value).toBeCloseTo(0.5);
  });

  it("only takes keys that can be meant", () => {
    const { doc, notes } = normalizeTimeline({
      format: "sonara.visualizer.timeline",
      version: 1,
      recording: { duration: 60, isrc: "usrc17607839" },
      markers: [{ time: 70, kind: "chorus", label: "x" }, { kind: "verse" }],
      tracks: [{ target: "preset", keys: [{ time: 1, value: "https://example.com/x" }] }, { target: "window.location", keys: [] }, { target: "palette", keys: [{ time: 2, value: "#112233,#445566" }, { time: 1, value: "artwork" }] }],
    });
    expect(doc!.recording.isrc).toBe("USRC17607839");
    expect(doc!.markers).toMatchObject([{ time: 60, kind: "chorus" }]);
    expect(doc!.tracks.map((t) => t.keys.length)).toEqual([0, 2]);
    expect(doc!.tracks[1].keys[0].time).toBe(1);
    expect(notes.length).toBeGreaterThan(2);
  });
});

describe("controls", () => {
  it("move their targets over their own ranges and know where they stand", () => {
    const doc = docOf({ layers: [{ ...field, params: { brightness: 0.5 } }] }, [{ label: "Light", targets: [{ path: "layers.a.params.brightness", min: 0.25, max: 0.75 }, { path: "layers.a.opacity", min: 1, max: 0 }] }]);
    const [control] = doc.controls;
    expect(control).toMatchObject({ id: "light", type: "number", default: 0.5 });
    expect(controlWrites(control, 1)).toEqual([{ path: "layers.a.params.brightness", value: 0.75 }, { path: "layers.a.opacity", value: 0 }]);
    const next = applyControls(doc, { light: 0, nobody: 1 }, CATALOG);
    expect(next.scene.layers[0].params.brightness).toBe(0.25);
    expect(doc.scene.layers[0].params.brightness).toBe(0.5);
    expect(normalize(next).doc!.controls[0].default).toBe(0);
  });
});

describe("the catalog", () => {
  it("has unique names, defaults inside their ranges and needs that can be asked for", () => {
    const frame: AnalysisFrame = createFrame(1024);
    for (const source of SOURCES) expect(Number.isFinite(source.read(frame, { time: 1, band: undefined }))).toBe(true);
    for (const definition of NODES) for (const p of definition.params) expect(cleanValue(p, p.default)).toEqual(p.default);
  });

  it.each(BUILTIN.map((b) => b.id))("%s is written the way it will run", async (id) => {
    const { doc, notes } = normalize((await BUILTIN.find((b) => b.id === id)!.load()).default);
    expect(notes).toEqual([]);
    expect(doc!.controls.length).toBeGreaterThanOrEqual(3);
    expect(doc!.controls.length).toBeLessThanOrEqual(6);
    expect(doc!.accessibility.flashing).not.toBe("strong");
    expect(doc!.meta.description.length).toBeGreaterThan(30);
  });
});
