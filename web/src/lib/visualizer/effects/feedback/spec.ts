import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";

export const PARAMS = [
  number("length", "How long it stays", 1.2, 0.05, 8, { unit: "s", step: 0.05, flash: 0.2 }),
  number("zoom", "Grows", 0.12, -1, 1),
  number("turn", "Turns", 0, -90, 90, { unit: "°/s", step: 1 }),
  number("rise", "Rises", 0, -1, 1),
  number("colors", "Colors change", 0, 0, 1),
  choice("mode", "Kind", "light", { light: "Light stays", veil: "Everything stays" }),
] as const;

export const feedback: EffectEntry = {
  spec: {
    type: "feedback",
    label: "Echo",
    help: "What was there a moment ago stays and drifts away",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 6,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
