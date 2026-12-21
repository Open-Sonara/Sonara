import { beforeAll, describe, expect, it } from "vitest";
import { BUILTIN } from "../presets/index";
import { definePreset } from "../presets/define";
import { BLENDS } from "./common";
import { LIMITS } from "./limits";
import { normalize, normalizeTimeline } from "./normalize";
import { TIMELINE_FORMAT, type PresetDocument } from "./types";

/** Uses everything a document can have. */
const rich = () =>
  JSON.parse(
    JSON.stringify(
      definePreset({
        name: "Everything",
        description: "Uses all parts of the format",
        category: "abstract",
        tags: ["a", "b"],
        flashing: "mild",
        motion: "medium",
        layers: [
          { id: "ground", type: "gradient" },
          { id: "bars", type: "spectrum", blend: "add", transform: { x: 0.2, rotation: 10 }, mask: { type: "layer", layer: "ground" }, effects: [{ type: "bloom" }] },
          { id: "code", type: "shader", params: { code: "vec4 draw(vec2 uv) { return vec4(0); }", image: "asset:pic" } },
        ],
        effects: [{ type: "bloom", params: { amount: 1 } }],
        camera: { mode: "orbit" },
        mappings: [
          { source: "bass", target: "layers.bars.params.height", min: 0.2, max: 0.9 },
          { source: "band", band: { from: 100, to: 300 }, target: "effects.0.amount", mode: "multiply", min: 1, max: 2 },
          { source: "treble", target: "layers.bars.effects.0.amount", min: 0, max: 1 },
        ],
        graph: {
          nodes: [
            { id: "s", type: "source", x: 0, y: 0, params: { source: "bass" } },
            { id: "f", type: "smooth", x: 10, y: 0, params: {} },
            { id: "o", type: "output", x: 20, y: 0, params: { target: "layers.ground.params.brightness", min: 0, max: 1 } },
          ],
          edges: [
            { from: "s.value", to: "f.value" },
            { from: "f.value", to: "o.value" },
          ],
        },
        transition: { type: "crossfade", duration: 2 },
        controls: [
          { label: "Height", targets: [{ path: "layers.bars.params.height", min: 0, max: 1 }] },
          { label: "Color", targets: [{ path: "layers.code.params.color_a" }] },
        ],
        fallback: { layers: [{ id: "ground", type: "gradient" }] },
      }),
    ),
  ) as Record<string, never>;

function withAssets(doc: Record<string, unknown>) {
  return { ...doc, assets: [{ id: "pic", name: "Picture", mime: "image/webp", data: "UklGRg==" }] };
}

describe("normalize", () => {
  it("keeps everything of a good document", () => {
    const { doc, notes } = normalize(withAssets(rich()));
    expect(notes).toEqual([]);
    expect(doc!.scene.layers.map((l) => l.id)).toEqual(["ground", "bars", "code"]);
    expect(doc!.scene.graph!.edges).toHaveLength(2);
    expect(doc!.scene.mappings).toHaveLength(3);
    expect(doc!.assets).toHaveLength(1);
    expect(doc!.fallback!.layers).toHaveLength(1);
    expect(doc!.controls[1]).toMatchObject({ type: "color", default: "palette:0" });
    // Shown again: no second check.
    expect(normalize(doc).doc).toBe(doc);
    expect(normalize(structuredClone(doc)).doc).toEqual(doc);
  });

  it("refuses what isn't a preset, with a reason", () => {
    const circle: Record<string, unknown> = { format: "sonara.visualizer.preset" };
    circle.self = circle;
    const thrower = Object.defineProperty({}, "format", { enumerable: true, get: () => { throw new Error("no"); } });
    for (const input of [null, undefined, 1, "x", [], () => 1, circle, thrower]) expect(normalize(input).error?.code).toBe("not_an_object");
    expect(normalize({}).error?.code).toBe("wrong_format");
    expect(normalize({ format: "sonara.visualizer.preset", version: "1" }).error?.code).toBe("wrong_format");
    expect(normalize({ format: "sonara.visualizer.preset", version: 2 }).error?.code).toBe("newer_version");
    expect(normalize({ format: "sonara.visualizer.preset", version: 1, x: "ü".repeat(LIMITS.document_bytes / 2) }).error?.code).toBe("too_large");
    expect(normalize({ format: "sonara.visualizer.preset", version: 1, scene: { layers: [{ type: "hologram" }] } }).error?.code).toBe("nothing_known");
  });

  it("leaves out what this version doesn't know and says so", () => {
    const raw = rich() as never as { scene: { layers: { id: string; type: string; effects?: unknown[] }[]; effects: unknown[] } };
    raw.scene.layers.unshift({ id: "holo", type: "hologram" });
    raw.scene.effects.unshift({ type: "sparkles" });
    raw.scene.layers[2].effects!.unshift({ type: "sparkles" });
    const { doc, notes } = normalize(withAssets(raw as never));
    expect(notes.map((n) => n.code)).toEqual(expect.arrayContaining(["unknown_layer", "unknown_effect"]));
    // Paths that count effects follow the one they meant.
    const targets = doc!.scene.mappings.map((m) => m.target);
    expect(targets).toEqual(["layers.bars.params.height"]);
    const shifted = structuredClone(raw) as unknown as { scene: { mappings: { target: string }[] } };
    shifted.scene.mappings[1].target = "effects.1.amount";
    shifted.scene.mappings[2].target = "layers.bars.effects.1.amount";
    expect(normalize(withAssets(shifted as never)).doc!.scene.mappings.map((m) => m.target)).toEqual(["layers.bars.params.height", "effects.0.amount", "layers.bars.effects.0.amount"]);
  });

  it("gives layers usable names and follows them everywhere", () => {
    const raw = { format: "sonara.visualizer.preset", version: 1, scene: { layers: [{ id: "My Bars", type: "spectrum" }, { id: "My Bars", type: "spectrum", mask: { type: "layer", layer: "My Bars" } }, { type: "gradient" }], mappings: [{ source: "bass", target: "layers.My Bars.params.height" }] } };
    const { doc } = normalize(raw);
    expect(doc!.scene.layers.map((l) => l.id)).toEqual(["my-bars", "my-bars-2", "gradient"]);
    expect(doc!.scene.layers[1].mask).toMatchObject({ layer: "my-bars" });
    expect(doc!.scene.mappings[0].target).toBe("layers.my-bars.params.height");
  });

  it("raises a claim that is too low", () => {
    const raw = { format: "sonara.visualizer.preset", version: 1, accessibility: { flashing: "none", motion: "still" }, scene: { layers: [{ id: "a", type: "gradient" }], mappings: [{ source: "beat", target: "layers.a.opacity", min: 0, max: 1 }] } };
    const { doc, notes } = normalize(raw);
    expect(doc!.accessibility).toEqual({ flashing: "strong", motion: "low" });
    expect(notes.map((n) => n.path)).toEqual(["accessibility.flashing", "accessibility.motion"]);
  });

  it("doesn't take addresses, foreign images, markup in places for names, or more code than allowed", () => {
    const big = "x".repeat(LIMITS.code_bytes);
    const raw = {
      format: "sonara.visualizer.preset",
      version: 1,
      meta: { name: "a\u0000b\nc", homepage: "javascript:alert(1)", tags: Array(50).fill("x") },
      scene: { layers: [{ id: "a", type: "shader", params: { image: "https://example.com/x.png", code: big } }, { id: "b", type: "shader", params: { image: "asset:nope", code: big } }, { id: "c", type: "shader", params: { code: big } }] },
      assets: [{ id: "a", mime: "image/svg+xml", data: "AAAA" }, { id: "b", mime: "image/png", data: "<script>" }],
    };
    const { doc } = normalize(raw);
    expect(doc!.meta.name).toBe("a b c");
    expect(doc!.meta.homepage).toBeUndefined();
    expect(doc!.meta.tags).toEqual(["x"]);
    expect(doc!.assets).toBeUndefined();
    expect(doc!.scene.layers.map((l) => l.params.image)).toEqual(["", "", ""]);
    expect(doc!.scene.layers.map((l) => (l.params.code as string).length === LIMITS.code_bytes)).toEqual([true, true, false]);
  });
});

// ---------------------------------------------------------------------------------------------------------------------

/** The same numbers every time: a failure can be found again by its number. */
function random(seed: number) {
  let x = (seed * 2654435761) >>> 0 || 1;
  const next = () => {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    return (x >>> 0) / 4294967296;
  };
  return { next, int: (n: number) => Math.floor(next() * n), of: <T>(list: readonly T[]): T => list[Math.floor(next() * list.length)] };
}

// Fresh objects every time: mutations change what they're given, and shared ones would grow from one document to the next.
const nonsense = (): unknown[] => [null, undefined, true, false, 0, -1, 1e308, NaN, Infinity, -0, 0.1 + 0.2, "", " ", "__proto__", "constructor", "layers.bars.opacity", "a".repeat(5000), "\ud800", "🎵".repeat(60), "\u0000\u2028", [], {}, [[]], [null], { at: 1 }, "palette:9", "#12345", "#ABCDEF", "asset:../../x", "bars", "effects.0.amount", "effects.9.amount", "gradient", "shader", "beat", "output", "strong", { __proto__: null, toString: 1 }];

type Place = { parent: Record<string | number, unknown>; key: string | number };

function places(root: unknown): Place[] {
  const out: Place[] = [];
  const walk = (value: unknown, depth: number) => {
    if (typeof value !== "object" || value === null || depth > 12) return;
    for (const key of Object.keys(value)) {
      out.push({ parent: value as Place["parent"], key });
      walk((value as Record<string, unknown>)[key], depth + 1);
    }
  };
  walk(root, 0);
  return out;
}

function mutate(doc: unknown, rng: ReturnType<typeof random>): void {
  const all = places(doc);
  if (!all.length) return;
  const { parent, key } = rng.of(all);
  switch (rng.int(7)) {
    case 0:
      delete parent[key];
      break;
    case 1: {
      const other = rng.of(all);
      try {
        parent[key] = structuredClone(other.parent[other.key]);
      } catch {
        parent[key] = null;
      }
      break;
    }
    case 2:
      if (Array.isArray(parent)) parent.push(...Array(1 + rng.int(20)).fill(parent[Number(key)]));
      else parent[`${key}x`] = parent[key];
      break;
    case 3:
      if (Array.isArray(parent)) parent.reverse();
      else parent[key] = (rng.next() - 0.5) * 10 ** rng.int(12);
      break;
    case 4:
      if (typeof parent[key] === "string") parent[key] = `${parent[key]}${rng.of(["", ".", " ", "2", "Ä"])}`.slice(rng.int(3));
      break;
    default:
      parent[key] = rng.of(nonsense());
  }
}

describe("normalize, with nonsense", () => {
  let good: PresetDocument[];
  beforeAll(async () => {
    good = [normalize(withAssets(rich())).doc!];
    for (const entry of BUILTIN) good.push(normalize((await entry.load()).default).doc!);
  });

  it("2,000 broken documents: never throws, and the result normalizes to itself", () => {
    let usable = 0;
    for (let i = 0; i < 2000; i += 1) {
      const rng = random(i + 1);
      const raw: unknown = JSON.parse(JSON.stringify(i % 3 ? rng.of(good) : rich()));
      for (let n = 1 + rng.int(12); n > 0; n -= 1) mutate(raw, rng);
      const first = normalize(raw);
      if (first.error) {
        expect(first.error.message, `#${i}`).toBeTruthy();
        continue;
      }
      usable += 1;
      const again = normalize(structuredClone(first.doc));
      expect(again.doc, `#${i}`).toEqual(first.doc);
      expect(again.notes, `#${i}`).toEqual([]);
      for (const layer of first.doc.scene.layers) {
        expect(BLENDS.some((b) => b.id === layer.blend), `#${i}`).toBe(true);
        expect(layer.opacity >= 0 && layer.opacity <= 1, `#${i}`).toBe(true);
      }
      expect(first.doc.scene.layers.length).toBeLessThanOrEqual(LIMITS.layers);
      expect(first.doc.controls.length).toBeLessThanOrEqual(LIMITS.controls);
    }
    // The mutations break parts, not everything: most documents must stay usable, or this proves nothing.
    expect(usable).toBeGreaterThan(1200);
  }, 60_000);

  it("the same for timelines", () => {
    const base = {
      format: TIMELINE_FORMAT,
      version: 1,
      meta: { name: "x" },
      recording: { title: "a", artist: "b", duration: 100, isrc: "USRC17607839" },
      markers: [{ id: "m", time: 3, end: 5, kind: "drop", label: "l", basis: "person" }],
      tracks: [
        { id: "t", target: "layers.bars.opacity", keys: [{ time: 1, value: 0, ease: "ease" }, { time: 2, value: 1, ease: "linear" }] },
        { id: "p", target: "preset", keys: [{ time: 0, value: "builtin:aurora" }] },
        { id: "c", target: "palette", keys: [{ time: 0, value: "#aabbcc,#112233" }] },
      ],
    };
    for (let i = 0; i < 500; i += 1) {
      const rng = random(i + 5000);
      const raw: unknown = structuredClone(base);
      for (let n = 1 + rng.int(8); n > 0; n -= 1) mutate(raw, rng);
      const first = normalizeTimeline(raw);
      if (first.error) continue;
      const again = normalizeTimeline(structuredClone(first.doc));
      expect(again.doc, `#${i}`).toEqual(first.doc);
      expect(again.notes, `#${i}`).toEqual([]);
    }
  });
});
