import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.3, 0, 1),
  number("size", "Size", 1.5, 1, 6, { unit: "px" }),
] as const;

export const grain: EffectEntry = {
  spec: {
    type: "grain",
    label: "Film grain",
    help: "Fine noise that moves, as on film",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 2,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
