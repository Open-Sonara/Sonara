import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.6, 0, 2, { flash: 0.5 }),
  number("threshold", "Only what is brighter than", 0.45, 0, 1, { flash: 0.2 }),
  number("radius", "Reach", 0.6, 0, 1),
] as const;

export const bloom: EffectEntry = {
  spec: {
    type: "bloom",
    label: "Glow",
    help: "Bright parts shine onto what is around them",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 10,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
