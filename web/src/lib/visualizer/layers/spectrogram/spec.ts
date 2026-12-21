import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { band, boolean, choice, gradient, integer, number } from "../../scene/schema";

const REACT = { group: "Reaction", advanced: true };

export const PARAMS = [
  choice("layout", "Layout", "left", { left: "Flows to the left", down: "Falls down", ring: "Turns like a record", tunnel: "Flows out of the center" }),
  number("seconds", "Shows the last", 10, 2, 60, { unit: "s", animatable: false }),
  gradient("colors", "Colors", ["palette:bg", "palette:1", "palette:0", "palette:text"], { help: "From quiet to loud" }),
  number("contrast", "Contrast", 1.3, 0.3, 4, { flash: 0.2 }),
  number("brightness", "Brightness", 1, 0, 2, { flash: 0.6 }),
  boolean("clear", "See-through where it’s quiet", true),
  number("radius", "Size of the hole", 0.22, 0.02, 0.8, { show_if: { key: "layout", values: ["ring", "tunnel"] } }),
  boolean("labels", "Frequencies on the edge", false, { show_if: { key: "layout", values: ["left", "down"] } }),
  band("range", "Frequencies", 40, 14_000, REACT),
  choice("scale", "Spread", "log", { log: "By octave", bark: "As the ear divides them", linear: "By Hz" }, REACT),
  integer("rows", "Steps of frequency", 256, 32, 512, { ...REACT, animatable: false }),
  number("sensitivity", "Sensitivity", 0, -24, 24, { ...REACT, unit: "dB" }),
  number("tilt", "More of the high notes", 3, 0, 9, { ...REACT, unit: "dB/oct" }),
  number("floor", "Hides quiet sounds", 0.3, 0, 0.8, REACT),
] as const;

export const spectrogram: LayerEntry = {
  spec: {
    type: "spectrogram",
    label: "Spectrogram",
    help: "All frequencies over the last seconds: every sound leaves its trace",
    group: "spectrum",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 10,
    coverage: 0.8,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({ spectrum: true, levels: true }),
  load: () => import("./layer"),
};
