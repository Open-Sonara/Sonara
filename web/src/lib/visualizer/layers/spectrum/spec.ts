import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { band, choice, gradient, integer, number } from "../../scene/schema";

export const PARAMS = [
  integer("bars", "Bars", 64, 8, 256),
  number("gap", "Space between them", 0.35, 0, 0.9, { flash: 0.1 }),
  number("rounding", "Rounded ends", 1, 0, 1),
  number("height", "Height", 0.7, 0, 1, { flash: 0.4 }),
  choice("base", "They stand", "bottom", { bottom: "At the bottom", center: "In the middle" }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"]),
  choice("color_by", "Colors run", "bar", { bar: "From left to right", level: "With the level" }),
  band("range", "Frequencies", 30, 16_000, { advanced: true }),
  number("fall", "Falls back in", 0.35, 0.02, 2, { unit: "s", advanced: true, animatable: false }),
] as const;

export const spectrum: LayerEntry = {
  spec: {
    type: "spectrum",
    label: "Spectrum",
    help: "One bar per range of frequencies",
    group: "spectrum",
    backends: ["webgl2", "canvas2d", "lite"],
    flashing: "none",
    motion: "medium",
    cost: 10,
    coverage: 0.4,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({ spectrum: true, levels: true }),
  load: () => import("./layer"),
};
