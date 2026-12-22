/**
 * Sonara Visualizer (Phase 44), editor: what in a scene can be moved by the music, the graph or a timeline, with names
 * people understand. Paths are the engine's (`scene/live.ts`); everything comes from the catalog's parameter lists, so
 * new layers and effects appear here by themselves. Editor pages only: it loads every spec.
 * Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { BACKGROUND_PARAMS, CAMERA_PARAMS, LAYER_PARAMS, PALETTE_PARAMS, SCENE_PARAMS, TRANSFORM_PARAMS } from "@/lib/visualizer/scene/common";
import { controlTypeOf } from "@/lib/visualizer/scene/controls";
import { targetIn, type Lookup } from "@/lib/visualizer/scene/live";
import type { ParamList, ParamSpec, ParamValues } from "@/lib/visualizer/scene/schema";
import type { Control, Effect, Layer, Scene } from "@/lib/visualizer/scene/types";

export type TargetKind = "number" | "color";

export interface TargetOption {
  /** "layers.bars.params.height", "scene.speed" …: the paths mappings, the graph and timelines use. */
  path: string;
  label: string;
  /** Where it is, for people: the layer's name, "Whole picture", "Camera". */
  group: string;
  /** The layer id, or "scene", "camera", "effects.<n>". */
  groupKey: string;
  spec: ParamSpec;
}

/** The name a layer goes by: its own, or its kind's. */
export function layerName(layer: Pick<Layer, "name" | "type">, lookup: Lookup = CATALOG): string {
  return layer.name?.trim() || lookup.layer(layer.type)?.spec.label || layer.type;
}

export function effectName(effect: Pick<Effect, "type">, lookup: Lookup = CATALOG): string {
  return lookup.effect(effect.type)?.spec.label ?? effect.type;
}

/** Whether a parameter is shown with these values (`show_if`). */
export function shownWith(spec: ParamSpec, list: ParamList, values: ParamValues | undefined): boolean {
  const rule = spec.show_if;
  if (!rule) return true;
  const other = list.find((s) => s.key === rule.key);
  const value = values && Object.hasOwn(values, rule.key) ? values[rule.key] : other?.default;
  return rule.values.includes(value as string | boolean);
}

function fits(spec: ParamSpec, kinds: readonly TargetKind[]): boolean {
  if (spec.animatable === false) return false;
  if (spec.type === "number" || spec.type === "integer") return kinds.includes("number") && spec.animatable === true;
  return spec.type === "color" && kinds.includes("color");
}

/** What can be moved, top layer first, then the whole picture. Hidden parameters (show_if) are left out. */
export function movableTargets(scene: Scene, lookup: Lookup = CATALOG, kinds: readonly TargetKind[] = ["number"]): TargetOption[] {
  return targetsWhere(scene, lookup, (spec) => fits(spec, kinds), false);
}

/** What a control of this type can set: any parameter of that kind, also ones the music can't move (a choice, a text). */
export function settableTargets(scene: Scene, type: Control["type"], lookup: Lookup = CATALOG): TargetOption[] {
  return targetsWhere(scene, lookup, (spec) => controlTypeOf(spec) === type, true);
}

function targetsWhere(scene: Scene, lookup: Lookup, test: (spec: ParamSpec) => boolean, all: boolean): TargetOption[] {
  const out: TargetOption[] = [];
  const add = (list: ParamList, values: ParamValues | undefined, prefix: string, group: string, groupKey: string) => {
    for (const spec of list) if (test(spec) && shownWith(spec, list, values)) out.push({ path: `${prefix}${spec.key}`, label: spec.label, group, groupKey, spec });
  };
  for (const layer of [...scene.layers].reverse()) {
    const entry = lookup.layer(layer.type);
    if (!entry) continue;
    const group = layerName(layer, lookup);
    add(all ? LAYER_PARAMS : LAYER_PARAMS.filter((s) => s.key === "opacity"), { visible: layer.visible, opacity: layer.opacity }, `layers.${layer.id}.`, group, layer.id);
    add(entry.spec.params, layer.params, `layers.${layer.id}.params.`, group, layer.id);
    add(TRANSFORM_PARAMS, { ...layer.transform }, `layers.${layer.id}.transform.`, group, layer.id);
    (layer.effects ?? []).forEach((effect, i) => {
      const spec = lookup.effect(effect.type)?.spec;
      if (spec) add(spec.params, effect.params, `layers.${layer.id}.effects.${i}.`, `${group}: ${spec.label}`, layer.id);
    });
  }
  scene.effects.forEach((effect, i) => {
    const spec = lookup.effect(effect.type)?.spec;
    if (spec) add(spec.params, effect.params, `effects.${i}.`, `${spec.label} (whole picture)`, `effects.${i}`);
  });
  if (all) add(BACKGROUND_PARAMS, scene.background, "background.", "Whole picture", "scene");
  add(SCENE_PARAMS, { speed: scene.speed }, "scene.", "Whole picture", "scene");
  add(PALETTE_PARAMS, { shift: scene.palette.shift, speed: scene.palette.speed }, "palette.", "Whole picture", "scene");
  if (usesCamera(scene, lookup)) add(CAMERA_PARAMS, scene.camera, "camera.", "Camera", "camera");
  return out;
}

/** The camera matters only to layers in space. */
export function usesCamera(scene: Scene, lookup: Lookup = CATALOG): boolean {
  return scene.layers.some((l) => lookup.layer(l.type)?.spec.group === "3d");
}

/** "Bars: Height" (or the path itself when it leads nowhere any more). */
export function targetLabel(scene: Scene, path: string, lookup: Lookup = CATALOG): string {
  const found = targetIn(scene, path, lookup);
  if (!found) return path;
  const p = path.split(".");
  if (found.layer) {
    const name = layerName(found.layer, lookup);
    if (p[2] === "effects") {
      const effect = found.layer.effects?.[Number(p[3])];
      return `${name}, ${effect ? effectName(effect, lookup) : "effect"}: ${found.spec.label}`;
    }
    return `${name}: ${found.spec.label}`;
  }
  if (p[0] === "effects") {
    const effect = scene.effects[Number(p[1])];
    return `${effect ? effectName(effect, lookup) : "Effect"}: ${found.spec.label}`;
  }
  if (p[0] === "camera") return `Camera: ${found.spec.label}`;
  return found.spec.label;
}

/** The number a path has in the document, or null. */
export function numberAt(scene: Scene, path: string, lookup: Lookup = CATALOG): number | null {
  const found = targetIn(scene, path, lookup);
  return found && typeof found.value === "number" ? found.value : null;
}
