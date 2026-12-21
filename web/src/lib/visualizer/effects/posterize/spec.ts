import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { integer, number } from "../../scene/schema";

export const PARAMS = [
  integer("steps", "Steps", 5, 2, 16, { flash: 0.3 }),
  number("dots", "Dots between the steps", 0.25, 0, 1),
  number("palette", "Colors of the palette", 0, 0, 1),
] as const;

export const posterize: EffectEntry = {
  spec: {
    type: "posterize",
    label: "Posterize",
    help: "A few steps of brightness, as on a printed poster",
    backends: ["webgl2"],
    flashing: "none",
    motion: "still",
    cost: 3,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
