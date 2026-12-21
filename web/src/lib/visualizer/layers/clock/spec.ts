import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, number } from "../../scene/schema";
import { font, ink, place, shadow, weight } from "../../scene/words";

export const PARAMS = [
  choice("format", "Hours", "auto", { auto: "As your language writes them", h24: "24 hours", h12: "12 hours" }),
  boolean("seconds", "Seconds", false),
  boolean("date", "Date", true),
  number("size", "Size", 0.22, 0.04, 0.8, { animatable: false }),
  place("center"),
  font("heading"),
  weight(300),
  ink(),
  number("night", "Darker at night", 0.4, 0, 0.9, { help: "From 22 to 6 o’clock", animatable: false }),
  shadow(0.3),
] as const;

export const clock: LayerEntry = {
  spec: {
    type: "clock",
    label: "Clock",
    help: "The time and date of this device",
    group: "text",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 2,
    coverage: 0.1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
