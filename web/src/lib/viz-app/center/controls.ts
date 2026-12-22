/**
 * Sonara Visualizer (Phase 44), U2: a preset's controls as the gallery's "Adjust" shows them: numbers as sliders, yes/no
 * as switches, choices as a list, colors. Gradients, texts and pictures are for the editor. The engine's catalog says what
 * a control's choices are; it's loaded only when somebody adjusts a preset.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetDocument } from "../document";

export type AdjustType = "number" | "boolean" | "choice" | "color";

export interface AdjustControl {
  id: string;
  label: string;
  help: string | null;
  type: AdjustType;
  /** As written in the preset. */
  default: number | boolean | string;
  choices: { value: string; label: string }[];
}

export interface Adjustable {
  controls: AdjustControl[];
  /** Controls only an editor can change (gradients, texts, pictures). */
  elsewhere: number;
}

const SIMPLE: readonly string[] = ["number", "boolean", "choice", "color"];
/** For a control the simpler scene without WebGL 2 has nothing for (the engine's `controlsIn`, as `Stage.controls`). */
export const WEBGL_ONLY = "Changes the picture only where the browser draws with WebGL 2.";
const COLOR = /^#[0-9a-f]{6}$/i;

/** A value somebody saved that still fits the control, or the preset's own. */
export function valueOf(control: AdjustControl, saved: unknown): number | boolean | string {
  switch (control.type) {
    case "number":
      return typeof saved === "number" && Number.isFinite(saved) ? Math.max(0, Math.min(1, saved)) : control.default;
    case "boolean":
      return typeof saved === "boolean" ? saved : control.default;
    case "choice":
      return typeof saved === "string" && control.choices.some((c) => c.value === saved) ? saved : control.default;
    case "color":
      return typeof saved === "string" && COLOR.test(saved) ? saved.toLowerCase() : control.default;
  }
}

/** The values that differ from the preset's own, to keep in the person's marks; null when none do. */
export function changedValues(controls: readonly AdjustControl[], values: Readonly<Record<string, unknown>>): Record<string, number | boolean | string> | null {
  const changed: Record<string, number | boolean | string> = {};
  for (const control of controls) {
    if (!Object.hasOwn(values, control.id)) continue;
    const value = valueOf(control, values[control.id]);
    const same = control.type === "number" ? Math.abs((value as number) - (control.default as number)) < 0.005 : value === control.default;
    if (!same) changed[control.id] = value;
  }
  return Object.keys(changed).length ? changed : null;
}

/** A number control's value for people: how far along it is. */
export function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

/** What one can adjust of a document (it went through the engine's checks when it was saved or loaded). */
export async function adjustable(doc: PresetDocument): Promise<Adjustable> {
  const [{ CATALOG }, { targetIn }, { controlsIn }] = await Promise.all([
    import("@/lib/visualizer/scene/catalog"),
    import("@/lib/visualizer/scene/live"),
    import("@/lib/visualizer/scene/controls"),
  ]);
  const simpler = doc.fallback ? new Set(controlsIn(doc.controls ?? [], doc.fallback, CATALOG)) : null;
  const controls: AdjustControl[] = [];
  let elsewhere = 0;
  for (const control of doc.controls ?? []) {
    if (!SIMPLE.includes(control.type)) {
      elsewhere++;
      continue;
    }
    const type = control.type as AdjustType;
    const spec = control.targets[0] ? targetIn(doc.scene, control.targets[0].path, CATALOG)?.spec : null;
    const choices = type === "choice" && spec?.type === "choice" ? spec.choices.map((c) => ({ value: c.value, label: c.label })) : [];
    if (type === "choice" && !choices.length) {
      elsewhere++;
      continue;
    }
    const help = [control.help, simpler && !simpler.has(control.id) ? WEBGL_ONLY : null].filter(Boolean).join(" ") || null;
    const base: AdjustControl = { id: control.id, label: control.label, help, type, default: fallbackFor(type, choices), choices };
    controls.push({ ...base, default: valueOf(base, control.default) });
  }
  return { controls, elsewhere };
}

function fallbackFor(type: AdjustType, choices: AdjustControl["choices"]): number | boolean | string {
  if (type === "number") return 0.5;
  if (type === "boolean") return false;
  if (type === "color") return "#ffffff";
  return choices[0]?.value ?? "";
}
