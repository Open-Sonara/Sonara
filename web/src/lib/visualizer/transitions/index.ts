/** Every transition: a file with a GLSL function and a Canvas 2D version, and one line here. */
import type { TransitionEntry } from "../scene/definitions";

const ALL = ["webgl2", "canvas2d", "lite"] as const;
const TWO = ["webgl2", "canvas2d"] as const;

export const TRANSITIONS: readonly TransitionEntry[] = [
  { spec: { id: "cut", label: "Cut", backends: ALL, flashing: "none", motion: "still" }, load: () => import("./crossfade") },
  { spec: { id: "crossfade", label: "Crossfade", backends: ALL, flashing: "none", motion: "still" }, load: () => import("./crossfade") },
  // Shaders, effects, transitions (V3)
  { spec: { id: "black", label: "Through black", backends: TWO, flashing: "none", motion: "still" }, load: () => import("./black") },
  { spec: { id: "color", label: "Through a color", backends: TWO, flashing: "none", motion: "still" }, load: () => import("./color") },
  { spec: { id: "blur", label: "Out of focus", backends: TWO, flashing: "none", motion: "still" }, load: () => import("./blur") },
  { spec: { id: "dissolve", label: "Dissolve", backends: TWO, flashing: "none", motion: "still" }, load: () => import("./dissolve") },
  { spec: { id: "luminance", label: "Light first", backends: TWO, flashing: "none", motion: "still" }, load: () => import("./luminance") },
  { spec: { id: "circle", label: "Circle", backends: TWO, flashing: "none", motion: "low" }, load: () => import("./circle") },
  { spec: { id: "blinds", label: "Blinds", backends: TWO, flashing: "none", motion: "low" }, load: () => import("./blinds") },
  { spec: { id: "diagonal", label: "Diagonal", backends: TWO, flashing: "none", motion: "low" }, load: () => import("./diagonal") },
  { spec: { id: "artwork", label: "Through the cover", backends: TWO, flashing: "none", motion: "low" }, load: () => import("./artwork") },
  { spec: { id: "particles", label: "Pieces", backends: TWO, flashing: "none", motion: "medium" }, load: () => import("./particles") },
];

/** When neither the person nor the preset says something else. */
export const DEFAULT_TRANSITION = { type: "crossfade", duration: 1.5 } as const;
