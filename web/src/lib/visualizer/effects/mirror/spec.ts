import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";

export const PARAMS = [
  choice("mode", "What is repeated", "left", { left: "The left half", right: "The right half", top: "The upper half", bottom: "The lower half", four: "A quarter" }),
  number("shift", "Move the picture", 0, -0.5, 0.5),
] as const;

export const mirror: EffectEntry = {
  spec: {
    type: "mirror",
    label: "Mirror",
    help: "One part of the picture, repeated",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 2,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
