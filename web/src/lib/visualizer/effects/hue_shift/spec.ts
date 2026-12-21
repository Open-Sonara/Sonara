import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("shift", "Turn the colors", 0.1, 0, 1, { help: "1 is once around, back to where they were" }),
  number("speed", "Turns per minute", 0, 0, 10),
] as const;

export const hueShift: EffectEntry = {
  spec: {
    type: "hue_shift",
    label: "Hue shift",
    help: "Other colors, just as light and as strong",
    backends: ["webgl2"],
    flashing: "none",
    motion: "still",
    cost: 4,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
