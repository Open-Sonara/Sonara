import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.6, 0, 2, { flash: 0.5 }),
  number("length", "Length", 0.5, 0, 1, { flash: 0.1 }),
  number("threshold", "Only what is brighter than", 0.35, 0, 1, { flash: 0.2 }),
  number("x", "Source, sideways", 0, -1.5, 1.5),
  number("y", "Source, up and down", 0, -1.5, 1.5),
] as const;

export const lightRays: EffectEntry = {
  spec: {
    type: "light_rays",
    label: "Light rays",
    help: "Bright parts throw rays, as the sun through clouds",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 10,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
