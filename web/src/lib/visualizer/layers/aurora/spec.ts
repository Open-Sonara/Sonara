import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, gradient, number } from "../../scene/schema";

export const PARAMS = [
  gradient("colors", "Colors, from low to high", ["palette:0", "palette:1", "palette:2"]),
  number("brightness", "Brightness", 0.6, 0, 1, { flash: 0.6 }),
  number("height", "Height of the lights", 0.5, 0, 1, { flash: 0.25 }),
  number("folds", "Folds", 0.5, 0, 1, { help: "How much the curtains wind" }),
  number("rays", "Rays", 0.5, 0, 1, { help: "Fine upright streaks" }),
  number("density", "How many", 0.5, 0, 1, { flash: 0.3 }),
  number("speed", "Movement", 1, 0, 3, { unit: "×" }),
  number("horizon", "Horizon", 0.3, 0.05, 0.6, { help: "Share of the picture under it", animatable: false, group: "Landscape" }),
  number("stars", "Stars", 0.6, 0, 1, { group: "Landscape" }),
  boolean("water", "Water in front", true, { group: "Landscape", help: "Mirrors the lights; off = a plain" }),
] as const;

export const aurora: LayerEntry = {
  spec: {
    type: "aurora",
    label: "Northern lights",
    help: "Curtains of light over a dark landscape",
    group: "shader",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 45,
    coverage: 0.8,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
