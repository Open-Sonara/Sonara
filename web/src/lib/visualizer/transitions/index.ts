/** Every transition: a file with a GLSL function and a Canvas 2D version, and one line here. */
import type { TransitionEntry } from "../scene/definitions";

const ALL = ["webgl2", "canvas2d", "lite"] as const;

export const TRANSITIONS: readonly TransitionEntry[] = [
  { spec: { id: "cut", label: "Cut", backends: ALL, flashing: "none", motion: "still" }, load: () => import("./crossfade") },
  { spec: { id: "crossfade", label: "Crossfade", backends: ALL, flashing: "none", motion: "still" }, load: () => import("./crossfade") },
];

/** When neither the person nor the preset says something else. */
export const DEFAULT_TRANSITION = { type: "crossfade", duration: 1.5 } as const;
