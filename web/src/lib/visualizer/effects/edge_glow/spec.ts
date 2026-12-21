import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("amount", "Strength", 0.8, 0, 2, { flash: 0.4 }),
  number("width", "Width", 2, 0.5, 8, { unit: "px" }),
  number("keep", "Picture between the lines", 0.35, 0, 1, { flash: 0.6 }),
  number("palette", "Colors of the palette", 0, 0, 1),
] as const;

export const edgeGlow: EffectEntry = {
  spec: {
    type: "edge_glow",
    label: "Outlines",
    help: "Edges light up like neon tubes",
    backends: ["webgl2"],
    flashing: "none",
    motion: "still",
    cost: 6,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
