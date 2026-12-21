import { describe, expect, it } from "vitest";
import { readDeclared, Slots } from "../layers/shader/declare";
import { normalize } from "../scene/normalize";
import { codeLayer } from "./code";
import { BUILTIN } from "./index";

const CODE = `uniform float twist; // "Twist" 0..4 = 1
uniform int rings;    // "Rings" 2..10 = 4
uniform bool round_;  // "Round" = true
vec4 draw(vec2 uv) { return vec4(twist); }`;

describe("presets written as shader code", () => {
  it("find the declared values and speak in the code's units", () => {
    const art = codeLayer("art", CODE, { opacity: 0.5 });
    expect(art.layer).toMatchObject({ id: "art", type: "shader", opacity: 0.5, params: { code: CODE, p1: 0.25, p2: 0.25, p3: 1 } });
    expect(art.path("rings")).toBe("layers.art.params.p2");
    expect(art.move("bass", "twist", 1, 3, { attack: 100 })).toEqual({ source: "bass", target: "layers.art.params.p1", min: 0.25, max: 0.75, attack: 100 });
    expect(art.target("twist")).toEqual({ path: "layers.art.params.p1" });
    expect(art.target("twist", 0, 2)).toEqual({ path: "layers.art.params.p1", min: 0, max: 0.5 });
    expect(() => art.path("nothing")).toThrow(/nothing/);
    // Thirteen numbers: one more than the layer has places for.
    expect(() => codeLayer("bad", Array.from({ length: 13 }, (_, i) => `uniform float v${i}; // 0..1`).join("\n"))).toThrow(/v12/);
  });

  it("start as their code says, and every control and connection names a value the code declares", async () => {
    for (const entry of BUILTIN) {
      const doc = normalize((await entry.load()).default).doc!;
      for (const layer of doc.scene.layers.filter((l) => l.type === "shader")) {
        const slots = new Slots();
        readDeclared(String(layer.params.code), slots);
        expect(slots.problems, entry.id).toEqual([]);
        const used = new Set(slots.params.flatMap((p) => p.slots));
        const paths = [...doc.controls.flatMap((c) => c.targets.map((t) => t.path)), ...doc.scene.mappings.map((m) => m.target)].filter((p) => p.startsWith(`layers.${layer.id}.params.p`));
        for (const path of paths) expect(used.has(path.split(".").at(-1)!), `${entry.id}: ${path}`).toBe(true);
      }
    }
  });
});
