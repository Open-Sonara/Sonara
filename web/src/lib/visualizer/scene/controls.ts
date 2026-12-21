/** Controls: the few settings of a preset that people see without opening an editor. */
import { type Lookup, targetIn, withValue } from "./live";
import { cleanValue, round, type ParamSpec, type ParamValue } from "./schema";
import type { Control, PresetDocument, Scene } from "./types";

export type ControlType = Control["type"];

/** What kind of control fits a parameter, or null (code and frequency ranges are for editors). */
export function controlTypeOf(spec: ParamSpec): ControlType | null {
  if (spec.type === "integer") return "number";
  return spec.type === "band" || spec.type === "code" ? null : spec.type;
}

/** What a control's value means for each of its targets. */
export function controlWrites(control: Control, value: ParamValue): { path: string; value: ParamValue }[] {
  return control.targets.map((target) => {
    if (control.type !== "number") return { path: target.path, value };
    const x = typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.min(1, value)) : 0;
    const { min = 0, max = 1 } = target;
    return { path: target.path, value: round(min + (max - min) * x) };
  });
}

/** Where a control stands in a scene: the first target decides. */
export function controlValue(scene: Scene, control: Pick<Control, "type" | "targets">, lookup: Lookup): ParamValue | null {
  const target = control.targets[0];
  const found = target ? targetIn(scene, target.path, lookup) : null;
  if (!found) return null;
  if (control.type !== "number") return found.value as ParamValue;
  const { min = 0, max = 1 } = target;
  return max === min ? 0 : round(Math.max(0, Math.min(1, ((found.value as number) - min) / (max - min))));
}

/**
 * The ids of the controls that change something in this scene. All of them for the scene a preset was written for; a
 * simpler version drawn without WebGL 2 (`fallback`) may lack the layers some controls move, and a page offers only these.
 */
export function controlsIn(controls: readonly Control[], scene: Scene, lookup: Lookup): string[] {
  return controls.filter((control) => control.targets.some((target) => targetIn(scene, target.path, lookup))).map((control) => control.id);
}

/** The document with some controls set, by control id. Unknown ids and values that don't fit are left out. */
export function applyControls(doc: PresetDocument, values: Readonly<Record<string, ParamValue>>, lookup: Lookup): PresetDocument {
  let { scene, fallback } = doc;
  for (const control of doc.controls) {
    if (!Object.hasOwn(values, control.id)) continue;
    for (const write of controlWrites(control, values[control.id])) {
      const spec = targetIn(scene, write.path, lookup)?.spec;
      if (spec) scene = withValue(scene, write.path, cleanValue(spec, write.value));
      const other = fallback && targetIn(fallback, write.path, lookup)?.spec;
      if (fallback && other) fallback = withValue(fallback, write.path, cleanValue(other, write.value));
    }
  }
  return { ...doc, scene, ...(fallback ? { fallback } : {}) };
}
