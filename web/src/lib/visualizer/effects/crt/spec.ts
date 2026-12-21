import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { integer, number } from "../../scene/schema";

export const PARAMS = [
  number("curve", "Curved glass", 0.3, 0, 1),
  number("lines", "Lines", 0.45, 0, 1, { flash: 0.3 }),
  integer("rows", "Number of lines", 240, 100, 540, { step: 10 }),
  number("mask", "Color stripes", 0.3, 0, 1, { flash: 0.3 }),
  number("bleed", "Soft sideways", 0.35, 0, 1),
  number("edges", "Dark edges", 0.35, 0, 1, { flash: 0.3 }),
] as const;

export const crt: EffectEntry = {
  spec: {
    type: "crt",
    label: "Tube screen",
    help: "Lines, color stripes and the curved glass of an old television",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 6,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
