/** The built-in presets: a file with `export default definePreset({…})`, and one line here. Loaded when chosen. */
import { normalize } from "../scene/normalize";
import type { PresetDocument } from "../scene/types";

export interface BuiltinEntry {
  id: string;
  load(): Promise<{ default: unknown }>;
}

/** In the order a gallery shows them. */
export const BUILTIN: readonly BuiltinEntry[] = [
  { id: "aurora", load: () => import("./aurora") },
  { id: "spectrum", load: () => import("./spectrum") },
  { id: "minimal", load: () => import("./minimal") },
  { id: "stardust", load: () => import("./stardust") },
  { id: "pulse", load: () => import("./pulse") },
  { id: "nebula", load: () => import("./nebula") },
  { id: "sakura", load: () => import("./sakura") },
  { id: "fluid", load: () => import("./fluid") },
];

export const DEFAULT_PRESET = "aurora";

/** A built-in preset, ready to show, or null when there is no such one. */
export async function loadBuiltin(id: string): Promise<PresetDocument | null> {
  const entry = BUILTIN.find((b) => b.id === id);
  if (!entry) return null;
  return normalize((await entry.load()).default).doc ?? null;
}
