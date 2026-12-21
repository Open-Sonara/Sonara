/**
 * Writing built-in presets: only what differs from the defaults. `loadBuiltin` runs the result through normalize.ts,
 * like any other preset, and a test fails when that has to change anything.
 */
import type { ParamValues } from "../scene/schema";
import { PRESET_FORMAT, PRESET_VERSION, type Control, type Effect, type Flashing, type Graph, type Layer, type Mapping, type Mask, type Motion, type PaletteSpec, type Transform, type TransitionSpec } from "../scene/types";

export interface LayerDraft extends Partial<Omit<Layer, "transform" | "mask" | "effects" | "params">> {
  id: string;
  type: string;
  transform?: Partial<Transform>;
  mask?: Partial<Mask> & Pick<Mask, "type">;
  effects?: EffectDraft[];
  params?: ParamValues;
}
export type EffectDraft = Pick<Effect, "type"> & Partial<Effect>;
export type MappingDraft = Pick<Mapping, "source" | "target"> & Partial<Mapping>;

export interface SceneDraft {
  /** A color or "palette:bg" (default); "transparent" for overlays. */
  background?: string;
  layers: LayerDraft[];
  effects?: EffectDraft[];
  camera?: ParamValues;
  palette?: Partial<PaletteSpec>;
  mappings?: MappingDraft[];
  graph?: Graph;
  transition?: TransitionSpec;
  speed?: number;
}

export interface PresetDraft extends SceneDraft {
  name: string;
  /** One or two plain sentences: what one sees, and what the music does to it. */
  description: string;
  category: string;
  tags: string[];
  /** More than what is worked out from the layers, when that says too little (shader code, for instance). */
  flashing?: Flashing;
  motion?: Motion;
  /** 3 to 6. The first is the most useful one. */
  controls: (Pick<Control, "label" | "targets"> & Partial<Control>)[];
  /** For browsers without WebGL 2, when a layer needs it. */
  fallback?: SceneDraft;
}

function sceneOf(draft: SceneDraft) {
  const { background, layers, effects = [], camera, palette = {}, mappings = [], graph, transition, speed } = draft;
  return {
    background: { color: background ?? "palette:bg" },
    layers,
    effects,
    palette,
    mappings: mappings.map((m, i) => ({ id: `m${i + 1}`, ...m })),
    ...(camera ? { camera } : {}),
    ...(graph ? { graph } : {}),
    ...(transition ? { transition } : {}),
    ...(speed === undefined ? {} : { speed }),
  };
}

export function definePreset(draft: PresetDraft): unknown {
  const { name, description, category, tags, flashing, motion, controls, fallback } = draft;
  return {
    format: PRESET_FORMAT,
    version: PRESET_VERSION,
    meta: { name, description, author: "Sonara", version: "1.0.0", license: "AGPL-3.0-or-later", category, tags },
    accessibility: { ...(flashing ? { flashing } : {}), ...(motion ? { motion } : {}) },
    scene: sceneOf(draft),
    controls: controls.map((c) => ({ id: c.label.toLowerCase().replace(/[^a-z0-9]+/g, "-"), ...c })),
    ...(fallback ? { fallback: sceneOf(fallback) } : {}),
  };
}

/** `move("bass", "layers.bars.params.height", 0.5, 0.9, { attack: 20 })`: something in the music moves a number. */
export function move(source: string, target: string, min: number, max: number, more: Partial<Mapping> = {}): MappingDraft {
  return { source, target, min, max, ...more };
}
