import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";

export const PARAMS = [
  number("size", "Size", 2.5, 0.5, 12, { unit: "%", help: "Of the picture’s height" }),
  choice("shape", "Shape", "square", { square: "Squares", dot: "Dots" }),
  number("gap", "Gap", 0, 0, 0.8, { flash: 0.4 }),
] as const;

export const pixelate: EffectEntry = {
  spec: {
    type: "pixelate",
    label: "Pixels",
    help: "Coarse squares or dots",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 3,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
