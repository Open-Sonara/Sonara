import { describe, expect, it } from "vitest";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { blankPreset, onlyLayer } from "./blank";
import {
  addEffect,
  addLayer,
  duplicateLayer,
  freeId,
  mappingId,
  moveControl,
  moveEffect,
  moveLayer,
  putControl,
  putMapping,
  removeEffect,
  removeLayer,
  resetLayer,
  setPalette,
  setValue,
  updateLayer,
} from "./edit";
import { floorFacts, loadOf, loadWord } from "./facts";
import { place, placeAll, problemsAt, sentence } from "./fields";
import { readyMade } from "./ready";
import { movableTargets, settableTargets, targetLabel, usesCamera } from "./targets";

/** A preset with a background and bars, made the way the editor makes them. */
function withBars(): PresetDocument {
  const added = addLayer(blankPreset("Test"), "spectrum");
  if (!added) throw new Error("no spectrum layer");
  return added.doc;
}

const mapping = (id: string, target: string, source = "bass") => ({ id, source, target, enabled: true, mode: "add" as const, min: 0, max: 1, sensitivity: 1, threshold: 0, curve: "linear", attack: 50, release: 300, invert: false });

describe("documents the editor starts from", () => {
  it("are valid documents with the catalog's defaults", () => {
    const doc = blankPreset("Mine");
    expect(doc.meta.name).toBe("Mine");
    expect(doc.scene.layers.map((l) => l.type)).toEqual(["gradient"]);
    const again = normalize(doc);
    expect(again.error).toBeUndefined();
    expect(again.doc).toEqual(doc);
    const only = onlyLayer("spectrum")!;
    expect(only.scene.layers).toHaveLength(1);
    expect(only.scene.transition?.type).toBe("cut");
    expect(onlyLayer("no_such_layer")?.scene.layers ?? []).toEqual([]);
  });
});

describe("changing a preset", () => {
  it("checks every value against its parameter and never changes the document it got", () => {
    const doc = withBars();
    const frozen = structuredClone(doc);
    const high = setValue(doc, "layers.spectrum.params.height", 7);
    expect(high.scene.layers[1].params.height).toBe(1);
    expect(setValue(doc, "layers.spectrum.params.nothing", 1)).toBe(doc);
    expect(doc).toEqual(frozen);
  });

  it("gives new layers free ids and puts them on top", () => {
    expect(freeId("spectrum", ["spectrum", "spectrum_2"])).toBe("spectrum_3");
    expect(freeId("3D Bars!", [])).toBe("d_bars_");
    const doc = withBars();
    const again = addLayer(doc, "spectrum")!;
    expect(again.id).toBe("spectrum_2");
    expect(again.doc.scene.layers.at(-1)?.id).toBe("spectrum_2");
    expect(addLayer(doc, "nothing")).toBeNull();
  });

  it("duplicates a layer right above it, with copies of what moves it", () => {
    const doc = putMapping(updateLayer(withBars(), "spectrum", { name: "Bars" }), mapping("m1", "layers.spectrum.params.height"));
    const copy = duplicateLayer(doc, "spectrum")!;
    expect(copy.doc.scene.layers.map((l) => l.id)).toEqual(["background", "spectrum", "spectrum_2"]);
    expect(copy.doc.scene.layers[2].name).toBe("Bars (copy)");
    expect(copy.doc.scene.mappings.map((m) => [m.id, m.target])).toEqual([
      ["m1", "layers.spectrum.params.height"],
      ["m2", "layers.spectrum_2.params.height"],
    ]);
  });

  it("takes away what only made sense with a removed layer", () => {
    let doc = putMapping(withBars(), mapping("m1", "layers.spectrum.params.height"));
    doc = putMapping(doc, mapping("m2", "scene.speed"));
    doc = putControl(doc, { id: "c1", label: "Bars", type: "number", default: 0.5, targets: [{ path: "layers.spectrum.params.height" }] });
    doc = updateLayer(doc, "background", { mask: { type: "layer", layer: "spectrum", size: 1, feather: 0, invert: false } });
    const out = removeLayer(doc, "spectrum");
    expect(out.scene.layers.map((l) => l.id)).toEqual(["background"]);
    expect(out.scene.mappings.map((m) => m.id)).toEqual(["m2"]);
    expect(out.controls).toEqual([]);
    expect(out.scene.layers[0].mask).toBeUndefined();
  });

  it("moves layers and controls within their lists", () => {
    const doc = withBars();
    expect(moveLayer(doc, "spectrum", 0).scene.layers.map((l) => l.id)).toEqual(["spectrum", "background"]);
    expect(moveLayer(doc, "spectrum", 9).scene.layers.map((l) => l.id)).toEqual(["background", "spectrum"]);
    let withControls = putControl(doc, { id: "a", label: "A", type: "number", default: 0, targets: [{ path: "scene.speed" }] });
    withControls = putControl(withControls, { id: "b", label: "B", type: "number", default: 0, targets: [{ path: "scene.speed" }] });
    expect(moveControl(withControls, "b", 0).controls.map((c) => c.id)).toEqual(["b", "a"]);
    expect(moveControl(withControls, "b", 5)).toBe(withControls);
  });

  it("names an empty name as no name, and resets only the parameters", () => {
    const named = updateLayer(withBars(), "spectrum", { name: "  " });
    expect(named.scene.layers[1].name).toBeUndefined();
    const changed = setValue(updateLayer(named, "spectrum", { opacity: 0.4 }), "layers.spectrum.params.height", 0.2);
    const reset = resetLayer(changed, "spectrum");
    expect(reset.scene.layers[1].params.height).toBe(0.7);
    expect(reset.scene.layers[1].opacity).toBe(0.4);
  });

  it("keeps what refers to an effect pointing at it when effects move or go", () => {
    const types = ["bloom", "vignette", "grain"];
    let doc = withBars();
    for (const type of types) doc = addEffect(doc, "scene", type) ?? doc;
    expect(doc.scene.effects).toHaveLength(3);
    const [first, second] = doc.scene.effects;
    const key = (e: (typeof doc.scene.effects)[number]) => Object.keys(e.params).find((k) => typeof e.params[k] === "number")!;
    const path = `effects.1.${key(second)}`;
    doc = putMapping(doc, mapping("m1", path));
    const moved = moveEffect(doc, "scene", 1, 0);
    expect(moved.scene.effects[0].type).toBe(second.type);
    expect(moved.scene.mappings[0].target).toBe(`effects.0.${key(second)}`);
    const removed = removeEffect(doc, "scene", 0);
    expect(removed.scene.effects[0].type).toBe(second.type);
    expect(removed.scene.mappings[0].target).toBe(`effects.0.${key(second)}`);
    expect(removeEffect(doc, "scene", 1).scene.mappings).toEqual([]);
    expect(first).toBeDefined();
  });

  it("mirrors the palette into the replacement scene", () => {
    const doc = { ...withBars(), fallback: { ...withBars().scene } };
    const next = setPalette(doc, { shift: 0.3 });
    expect(next.scene.palette.shift).toBe(0.3);
    expect(next.fallback?.palette.shift).toBe(0.3);
  });
});

describe("what can be moved and set", () => {
  it("lists animatable numbers top layer first, and what a control may set", () => {
    const doc = withBars();
    const movable = movableTargets(doc.scene);
    expect(movable[0].groupKey).toBe("spectrum");
    expect(movable.some((t) => t.path === "layers.spectrum.params.height")).toBe(true);
    expect(movable.some((t) => t.path === "scene.speed")).toBe(true);
    expect(movable.some((t) => t.path === "layers.spectrum.visible")).toBe(false);
    expect(settableTargets(doc.scene, "boolean").some((t) => t.path === "layers.spectrum.visible")).toBe(true);
    expect(usesCamera(doc.scene)).toBe(false);
    expect(targetLabel(doc.scene, "layers.spectrum.params.height")).toMatch(/: Height$/);
    expect(targetLabel(doc.scene, "layers.gone.params.height")).toBe("layers.gone.params.height");
  });

  it("offers ready-made connections that aren't there yet, with free ids", () => {
    const doc = putMapping(withBars(), mapping("m1", "scene.speed", "loudness"));
    const offered = readyMade(doc.scene);
    expect(offered.length).toBeGreaterThan(2);
    expect(offered.some((r) => r.key === "speed:scene")).toBe(false);
    expect(new Set(offered.map((r) => r.mapping.id)).size).toBe(offered.length);
    expect(offered.every((r) => r.mapping.id !== "m1")).toBe(true);
    const grow = offered.find((r) => r.key === "grow:layers.spectrum")!;
    expect(grow.mapping).toMatchObject({ source: "bass", target: "layers.spectrum.transform.scale", mode: "multiply" });
    expect(mappingId(["m1", "m3"])).toBe("m2");
  });
});

describe("the server's refusals", () => {
  it("land on the field they name", () => {
    const doc = putMapping(withBars(), mapping("m1", "scene.speed"));
    expect(place("document.scene.layers.1.params.height", doc)).toEqual({ at: "layers.spectrum.params.height", tab: "layers", layer: "spectrum" });
    expect(place("document.scene.mappings.0.attack", doc)).toEqual({ at: "mapping:m1", tab: "react" });
    expect(place("document.meta.name", doc)).toEqual({ at: "meta.name", tab: "details" });
    expect(place("name", doc)).toEqual({ at: "meta.name", tab: "details" });
    expect(place("document.scene.speed", doc)).toEqual({ at: "scene.speed", tab: "simple" });
    expect(place("document.scene.layers.9", doc)).toEqual({ at: "layers", tab: "layers" });
    expect(place("document.something", doc)).toEqual({ at: "document", tab: "details" });
    const placed = placeAll({ "document.meta.name": ["is too long"], "meta.name": ["is too long", "is empty"] }, doc);
    expect(placed).toEqual([{ at: "meta.name", tab: "details", messages: ["is too long", "is empty"] }]);
    expect(problemsAt(placed, "meta.name")).toHaveLength(2);
    expect(problemsAt(null, "meta.name")).toEqual([]);
    expect(sentence(["must be 0 to 1"])).toBe("Must be 0 to 1.");
    expect(sentence([])).toBe("");
  });
});

describe("facts about a preset", () => {
  it("say the least it must declare and when saving raises it", () => {
    const doc = withBars();
    const facts = floorFacts(doc);
    expect(facts.said).toEqual({ flashing: doc.accessibility.flashing, motion: doc.accessibility.motion });
    expect(facts.raised.flashing).toBe(false);
    const quiet = { ...doc, accessibility: { ...doc.accessibility, flashing: "none" as const, motion: "still" as const } };
    const raised = floorFacts(quiet);
    expect(raised.raised.motion).toBe(raised.floor.motion !== "still");
    if (raised.floor.motion !== "still") expect(raised.motion.length).toBeGreaterThan(0);
  });

  it("estimate the load from the catalog", () => {
    const doc = withBars();
    const load = loadOf(doc.scene);
    expect(load.cost).toBeGreaterThan(0);
    expect(load.heaviest.length).toBeLessThanOrEqual(3);
    expect(loadOf({ ...doc.scene, layers: doc.scene.layers.map((l) => ({ ...l, visible: false })) }).cost).toBe(0);
    expect([loadWord(10), loadWord(80), loadWord(150), loadWord(400)]).toEqual(["Light", "Medium", "Heavy", "Very heavy"]);
  });
});
