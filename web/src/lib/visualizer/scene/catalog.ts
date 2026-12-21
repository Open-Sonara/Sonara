/**
 * Everything a preset can contain, in one place: what layers, effects and transitions there are (from their index
 * files), and the same as plain data for editors, the server's checks and the documentation. scripts/visualizer-lab/
 * export-catalog.mjs writes `buildCatalog()` to the server; a test fails when that file is stale.
 */
import { EFFECTS } from "../effects/index";
import { LAYERS } from "../layers/index";
import { TRANSITIONS } from "../transitions/index";
import { BACKGROUND_PARAMS, BLENDS, CAMERA_PARAMS, CATEGORIES, LAYER_PARAMS, MASKS, PALETTE_PARAMS, SCENE_PARAMS, TRANSFORM_PARAMS } from "./common";
import { CURVES } from "./curves";
import type { EffectEntry, LayerEntry, TransitionEntry } from "./definitions";
import { LIMITS } from "./limits";
import type { Lookup } from "./live";
import { NODES } from "./nodes";
import { PALETTE_BEHAVIORS, PALETTE_SOURCES } from "./palette";
import { SOURCES } from "./sources";
import type { Backend, PresetDocument, Scene } from "./types";

const layers = new Map<string, LayerEntry>(LAYERS.map((l) => [l.spec.type, l]));
const effects = new Map<string, EffectEntry>(EFFECTS.map((e) => [e.spec.type, e]));
const transitions = new Map<string, TransitionEntry>(TRANSITIONS.map((t) => [t.spec.id, t]));

/** Finds layer and effect types; tests and the floor's vectors bring their own. */
export const CATALOG: Lookup = {
  layer: (type) => layers.get(type) ?? null,
  effect: (type) => effects.get(type) ?? null,
};

export function transitionById(id: string): TransitionEntry | null {
  return transitions.get(id) ?? null;
}

/** Which backends show a scene as it is meant: all layers and effects can be drawn. */
export function backendsOf(scene: Scene, lookup: Lookup = CATALOG): Backend[] {
  const all: Backend[] = ["webgl2", "canvas2d", "lite"];
  return all.filter(
    (backend) =>
      scene.layers.every((l) => !l.visible || lookup.layer(l.type)?.spec.backends.includes(backend)) &&
      scene.effects.every((e) => !e.enabled || lookup.effect(e.type)?.spec.backends.includes(backend)),
  );
}

/** The catalog as data. `builtin`: the built-in presets, already normalized. */
export function buildCatalog(builtin: Readonly<Record<string, PresetDocument>> = {}) {
  return {
    format: "sonara.visualizer.catalog",
    version: 1,
    limits: LIMITS,
    categories: CATEGORIES,
    sources: SOURCES.map(({ id, label, kind, needs, estimated, help }) => ({ id, label, kind, needs, estimated, ...(help ? { help } : {}) })),
    blends: BLENDS.map(({ id, label }) => ({ id, label })),
    masks: MASKS,
    curves: CURVES,
    transitions: TRANSITIONS.map((t) => t.spec),
    layers: LAYERS.map((l) => l.spec),
    effects: EFFECTS.map((e) => e.spec),
    nodes: NODES.map(({ type, label, group, help, inputs, outputs, params, event }) => ({ type, label, group, ...(help ? { help } : {}), ...(event ? { event } : {}), inputs, outputs, params })),
    layer: LAYER_PARAMS,
    transform: TRANSFORM_PARAMS,
    background: BACKGROUND_PARAMS,
    scene: SCENE_PARAMS,
    camera: CAMERA_PARAMS,
    palette: { sources: PALETTE_SOURCES, behaviors: PALETTE_BEHAVIORS, params: PALETTE_PARAMS },
    builtin: Object.entries(builtin).map(([id, doc]) => ({
      id,
      name: doc.meta.name,
      description: doc.meta.description,
      category: doc.meta.category,
      tags: doc.meta.tags,
      flashing: doc.accessibility.flashing,
      motion: doc.accessibility.motion,
      backends: backendsOf(doc.scene).concat(doc.fallback && !backendsOf(doc.scene).includes("canvas2d") ? ["canvas2d"] : []),
    })),
  };
}
export type Catalog = ReturnType<typeof buildCatalog>;
