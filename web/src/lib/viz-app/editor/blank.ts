/**
 * Sonara Visualizer (Phase 44), editor: documents the editor starts from: a new preset (one soft gradient, nothing else),
 * and a preset of a single layer for the picker's small pictures. Both go through the engine's normalize, so every value
 * is the catalog's default.
 * Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import type { Lookup } from "@/lib/visualizer/scene/live";
import { normalize } from "@/lib/visualizer/scene/normalize";
import { PRESET_FORMAT, PRESET_VERSION, type PresetDocument } from "@/lib/visualizer/scene/types";

function draft(name: string, layers: { id: string; type: string; name?: string }[], transition = true) {
  return {
    format: PRESET_FORMAT,
    version: PRESET_VERSION,
    meta: { name, description: "", author: "", version: "1.0.0", license: "", category: "abstract", tags: [] },
    accessibility: {},
    scene: { background: { color: "palette:bg" }, layers, effects: [], palette: {}, mappings: [], ...(transition ? {} : { transition: { type: "cut", duration: 0 } }) },
    controls: [],
  };
}

/** What "New preset" starts with. */
export function blankPreset(name = "New preset", lookup: Lookup = CATALOG): PresetDocument {
  const layers = lookup.layer("gradient") ? [{ id: "background", type: "gradient", name: "Background" }] : [];
  const result = normalize(draft(name, layers), lookup);
  if (!result.doc) throw new Error("A new preset couldn't be made.");
  return result.doc;
}

/** A preset of one layer with its defaults, cut in without a transition: for a small picture of the layer type. */
export function onlyLayer(type: string, lookup: Lookup = CATALOG): PresetDocument | null {
  return normalize(draft(type, [{ id: "only", type }], false), lookup).doc ?? null;
}
