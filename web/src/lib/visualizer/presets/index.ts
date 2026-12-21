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
  { id: "stardust", load: () => import("./stardust") },
  { id: "halo", load: () => import("./halo") },
  { id: "nebula", load: () => import("./nebula") },
  { id: "minimal", load: () => import("./minimal") },
  { id: "vinyl", load: () => import("./vinyl") },
  { id: "pulse", load: () => import("./pulse") },
  { id: "resonance", load: () => import("./resonance") },
  { id: "sakura", load: () => import("./sakura") },
  { id: "karaoke", load: () => import("./karaoke") },
  { id: "fluid", load: () => import("./fluid") },
  { id: "oscilloscope", load: () => import("./oscilloscope") },
  { id: "cinema", load: () => import("./cinema") },
  { id: "spectrogram", load: () => import("./spectrogram") },
  { id: "vu-meters", load: () => import("./vu-meters") },
  { id: "retro-crt", load: () => import("./retro-crt") },
  { id: "feedback", load: () => import("./feedback") },
  { id: "genesis", load: () => import("./genesis") },
  { id: "ocean", load: () => import("./ocean") },
  { id: "prism", load: () => import("./prism") },
  { id: "eclipse", load: () => import("./eclipse") },
  { id: "tunnel", load: () => import("./tunnel") },
  { id: "kaleidoscope", load: () => import("./kaleidoscope") },
  { id: "ambient", load: () => import("./ambient") },
  { id: "horizon", load: () => import("./horizon") },
  { id: "neon-city", load: () => import("./neon-city") },
  { id: "orrery", load: () => import("./orrery") },
];

export const DEFAULT_PRESET = "aurora";

/** A built-in preset, ready to show, or null when there is no such one. */
export async function loadBuiltin(id: string): Promise<PresetDocument | null> {
  const entry = BUILTIN.find((b) => b.id === id);
  if (!entry) return null;
  return normalize((await entry.load()).default).doc ?? null;
}
