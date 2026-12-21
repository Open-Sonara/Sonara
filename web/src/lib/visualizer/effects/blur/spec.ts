import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.4, 0, 1),
  choice("where", "Where", "all", { all: "Everywhere", edges: "Around the center", ends: "Top and bottom" }),
  number("focus", "Sharp part", 0.4, 0, 1, { show_if: { key: "where", values: ["edges", "ends"] } }),
] as const;

export const blur: EffectEntry = {
  spec: {
    type: "blur",
    label: "Blur",
    help: "Soft all over, or only toward the edges",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 8,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
