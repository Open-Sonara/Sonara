import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.35, 0, 1),
  choice("direction", "Direction", "edges", { edges: "Toward the edges", sideways: "Sideways" }),
] as const;

export const chromatic: EffectEntry = {
  spec: {
    type: "chromatic",
    label: "Color fringes",
    help: "Red and blue drift apart, as in a cheap lens",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 5,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
