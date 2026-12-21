import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { integer, number } from "../../scene/schema";

export const PARAMS = [
  integer("segments", "Slices", 6, 2, 24),
  number("angle", "Turn", 0, 0, 1),
  number("speed", "Turns per minute", 0.5, -10, 10),
  number("zoom", "Size", 1, 0.3, 4, { unit: "×" }),
  number("x", "Sideways", 0.2, -1, 1, { help: "Where the slice is taken from" }),
  number("y", "Up and down", 0.1, -1, 1),
] as const;

export const kaleidoscope: EffectEntry = {
  spec: {
    type: "kaleidoscope",
    label: "Kaleidoscope",
    help: "A slice of the picture, mirrored around the center",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 4,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
