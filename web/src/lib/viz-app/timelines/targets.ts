/**
 * Sonara Visualizer (Phase 44): what a timeline's track can move, with names a person understands. The one interface the
 * editor asks (`timelineTargets`, `describeTarget`): the preset, its colors and its transition; then the numbers of the
 * preset that plays at that moment (its layers, effects and camera), the whole picture's speed and the turning of the
 * colors. Paths are the engine's mapping targets (`scene/live.ts`), so the same names serve the preset editor's picker.
 *
 * Pure: the catalog and the parameter lists come in as arguments (the editor loads them with `import()`), so nothing of the
 * engine is part of a page's first load.
 * Not desktop-synced; no `next/*` imports.
 */
import type { EffectEntry, LayerEntry } from "@/lib/visualizer/scene/definitions";
import type { ParamSpec } from "@/lib/visualizer/scene/schema";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { type ChoiceTarget, isChoiceTarget } from "./edit";

export interface TargetLookup {
  layer(type: string): LayerEntry | null;
  effect(type: string): EffectEntry | null;
}

/** The engine's lists of the values every scene has (`scene/common.ts`). */
export interface TargetLists {
  layer: readonly ParamSpec[];
  transform: readonly ParamSpec[];
  camera: readonly ParamSpec[];
  scene: readonly ParamSpec[];
  palette: readonly ParamSpec[];
}

export interface TimelineTarget {
  path: string;
  /** "Gap", "Speed"; with `where` in front where a list mixes groups. */
  label: string;
  /** "Choices", "Whole picture", "Camera", the layer's name, "Effects". */
  group: string;
  kind: "choice" | "number" | "switch";
  min: number;
  max: number;
  step: number;
  unit: string;
  default: number;
  help: string;
}

export const CHOICE_LABELS: Record<ChoiceTarget, { label: string; help: string }> = {
  preset: { label: "Preset", help: "Which preset shows from here on" },
  palette: { label: "Colors", help: "Which colors the picture takes from here on" },
  transition: { label: "Transition", help: "How the next change of preset comes in" },
};

function choice(target: ChoiceTarget): TimelineTarget {
  return { path: target, label: CHOICE_LABELS[target].label, group: "Choices", kind: "choice", min: 0, max: 0, step: 0, unit: "", default: 0, help: CHOICE_LABELS[target].help };
}

/** A parameter a timeline can move: a number or a switch that connections may move too. */
function movable(spec: ParamSpec): boolean {
  return spec.animatable === true && (spec.type === "number" || spec.type === "boolean");
}

function fromSpec(path: string, spec: ParamSpec, group: string): TimelineTarget {
  if (spec.type === "boolean") return { path, label: spec.label, group, kind: "switch", min: 0, max: 1, step: 1, unit: "", default: spec.default ? 1 : 0, help: spec.help ?? "" };
  const n = spec as Extract<ParamSpec, { type: "number" | "integer" }>;
  return { path, label: n.label, group, kind: "number", min: n.min, max: n.max, step: n.step, unit: n.unit ?? "", default: n.default, help: n.help ?? "" };
}

/** Everything a track can move with this preset playing (null: only what every preset has). */
export function timelineTargets(preset: PresetDocument | null, lookup: TargetLookup, lists: TargetLists): TimelineTarget[] {
  const out: TimelineTarget[] = [choice("preset"), choice("palette"), choice("transition")];
  for (const spec of lists.scene) if (movable(spec)) out.push(fromSpec(`scene.${spec.key}`, spec, "Whole picture"));
  for (const spec of lists.palette) if (movable(spec)) out.push(fromSpec(`palette.${spec.key}`, spec, "Whole picture"));
  if (!preset) return out;
  const scene = preset.scene;
  for (const layer of scene.layers) {
    const entry = lookup.layer(layer.type);
    if (!entry) continue;
    const group = layer.name?.trim() || entry.spec.label;
    for (const spec of lists.layer) if (movable(spec)) out.push(fromSpec(`layers.${layer.id}.${spec.key}`, spec, group));
    for (const spec of entry.spec.params) if (movable(spec)) out.push(fromSpec(`layers.${layer.id}.params.${spec.key}`, spec, group));
    for (const spec of lists.transform) if (movable(spec)) out.push(fromSpec(`layers.${layer.id}.transform.${spec.key}`, spec, group));
    (layer.effects ?? []).forEach((effect, n) => {
      const e = lookup.effect(effect.type);
      if (e) for (const spec of e.spec.params) if (movable(spec)) out.push(fromSpec(`layers.${layer.id}.effects.${n}.${spec.key}`, spec, `${group}: ${e.spec.label}`));
    });
  }
  scene.effects.forEach((effect, n) => {
    const e = lookup.effect(effect.type);
    if (e) for (const spec of e.spec.params) if (movable(spec)) out.push(fromSpec(`effects.${n}.${spec.key}`, spec, `Effect: ${e.spec.label}`));
  });
  if (scene.layers.some((l) => lookup.layer(l.type)?.spec.group === "3d"))
    for (const spec of lists.camera) if (movable(spec)) out.push(fromSpec(`camera.${spec.key}`, spec, "Camera"));
  return out;
}

/**
 * The target behind a path, also when the preset playing then doesn't have it (another preset may: the engine skips what
 * isn't there). `known` false then, with the path as its name.
 */
export function describeTarget(path: string, preset: PresetDocument | null, lookup: TargetLookup, lists: TargetLists): TimelineTarget & { known: boolean } {
  if (isChoiceTarget(path)) return { ...choice(path), known: true };
  const found = timelineTargets(preset, lookup, lists).find((t) => t.path === path);
  if (found) return { ...found, known: true };
  // Paths every scene has keep their name without a preset.
  const [head, key] = path.split(".");
  const general = head === "camera" ? lists.camera : head === "scene" ? lists.scene : head === "palette" ? lists.palette : null;
  const spec = general?.find((s) => s.key === key);
  if (spec && movable(spec)) return { ...fromSpec(path, spec, head === "camera" ? "Camera" : "Whole picture"), known: true };
  return { path, label: path, group: "Not in this preset", kind: "number", min: -10_000, max: 10_000, step: 0.01, unit: "", default: 0, help: "The preset playing here doesn’t have this. Another one may: where it’s missing, nothing happens.", known: false };
}

/** "Bars: Gap", "Speed": a target's name where it stands alone. */
export function targetName(target: Pick<TimelineTarget, "label" | "group">): string {
  return target.group === "Choices" || target.group === "Whole picture" ? target.label : `${target.group}: ${target.label}`;
}

/** A value as it reads: "0.4×", "Shown". */
export function formatValue(target: Pick<TimelineTarget, "kind" | "unit" | "step">, value: number): string {
  if (target.kind === "switch") return value >= 0.5 ? "On" : "Off";
  const digits = target.step >= 1 ? 0 : target.step >= 0.1 ? 1 : 2;
  const text = Number(value.toFixed(digits)).toString();
  return target.unit ? `${text}${target.unit.length <= 1 || target.unit === "°" ? "" : " "}${target.unit}` : text;
}
