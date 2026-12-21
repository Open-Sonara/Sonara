/**
 * Presets whose picture is shader code. The code declares its values (`uniform float twist; // "Twist" 0..4 = 1.5`);
 * this works out where the layer keeps them, so that controls and mappings can name them in the code's own units.
 */
import { readDeclared, Slots, startValues, toSlot, type DeclaredParam } from "../layers/shader/declare";
import type { Control, Mapping } from "../scene/types";
import { move, type LayerDraft, type MappingDraft } from "./define";

export interface CodeLayer {
  layer: LayerDraft;
  /** The document path of a declared value. */
  path(name: string): string;
  /** Something in the music moves a declared value, from `min` to `max` in the code's units. */
  move(source: string, name: string, min: number, max: number, more?: Partial<Mapping>): MappingDraft;
  /** A control's target: a declared value, over all of its range or from `min` to `max` in the code's units. */
  target(name: string, min?: number, max?: number): Control["targets"][number];
}

export function codeLayer(id: string, code: string, more: Omit<LayerDraft, "id" | "type"> = {}): CodeLayer {
  const slots = new Slots();
  readDeclared(code, slots);
  // Built-in code is checked by its tests: a mistake here should be loud.
  if (slots.problems.length) throw new Error(`${id}: ${slots.problems.map((p) => `line ${p.line}: ${p.message}`).join("; ")}`);
  const find = (name: string): DeclaredParam => {
    const found = slots.params.find((p) => p.name === name);
    if (!found) throw new Error(`${id}: the code declares no “${name}”.`);
    return found;
  };
  const path = (name: string) => `layers.${id}.params.${find(name).slots[0]}`;
  return {
    layer: { ...more, id, type: "shader", params: { ...startValues(slots.params), ...more.params, code } },
    path,
    move: (source, name, min, max, extra = {}) => move(source, path(name), toSlot(find(name), min), toSlot(find(name), max), extra),
    target: (name, min, max) => ({ path: path(name), ...(min === undefined ? {} : { min: toSlot(find(name), min) }), ...(max === undefined ? {} : { max: toSlot(find(name), max) }) }),
  };
}
