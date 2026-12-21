import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { color, number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.5, 0, 1, { flash: 0.3 }),
  number("size", "Free center", 0.55, 0, 1),
  number("round", "Round instead of along the edges", 0.5, 0, 1, { advanced: true }),
  color("color", "Color", "#000000"),
] as const;

export const vignette: EffectEntry = {
  spec: {
    type: "vignette",
    label: "Dark edges",
    help: "The picture fades toward its edges",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 2,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
