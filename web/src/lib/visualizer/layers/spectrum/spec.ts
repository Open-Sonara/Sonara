import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { band, boolean, choice, color, gradient, integer, number } from "../../scene/schema";

const CIRCLE = { group: "Circle", show_if: { key: "layout", values: ["circle"] } };
const LINE = { group: "Shape", show_if: { key: "style", values: ["line", "area"] } };
const BLOCKS = { group: "Shape", show_if: { key: "style", values: ["blocks"] } };
const PEAKS = { group: "Peaks", show_if: { key: "peaks", values: [true] } };
const REACT = { group: "Reaction", advanced: true };
const RANGE = { group: "Frequency ranges", advanced: true, show_if: { key: "ranges", values: [true] } };

export const PARAMS = [
  choice("style", "Drawn as", "bars", { bars: "Bars", blocks: "Blocks", line: "Line", area: "Area" }, { group: "Shape" }),
  choice("layout", "Layout", "vertical", { vertical: "Upright", horizontal: "Sideways", circle: "In a circle" }, { group: "Shape" }),
  integer("bars", "Bars", 64, 8, 256, { group: "Shape" }),
  number("gap", "Space between them", 0.35, 0, 0.9, { flash: 0.1, group: "Shape" }),
  number("rounding", "Rounded ends", 1, 0, 1, { group: "Shape" }),
  number("height", "Height", 0.7, 0, 1, { flash: 0.4, group: "Shape" }),
  choice("base", "They stand", "bottom", { bottom: "At the bottom", center: "In the middle", top: "At the top" }, { group: "Shape" }),
  integer("blocks", "Blocks", 24, 4, 64, { ...BLOCKS, help: "In a bar at full height" }),
  number("unlit", "Unlit blocks", 0.08, 0, 0.5, BLOCKS),
  number("thickness", "Line width", 5, 0, 40, { ...LINE, step: 0.5, help: "In thousandths of the picture’s height" }),
  number("fill", "Surface under the line", 0.5, 0, 1, { ...LINE, flash: 0.2 }),
  number("glow", "Glow of the line", 0.4, 0, 1, { ...LINE, flash: 0.1 }),
  choice("mirror", "Mirrored", "none", { none: "No", middle: "Low notes in the middle", edges: "Low notes at the edges" }, { group: "Shape" }),
  choice("stereo", "Left and right", "mix", { mix: "Together", side: "Side by side", mirror: "Mirrored", opposite: "Back to back" }, { group: "Shape" }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { group: "Colors" }),
  choice("color_by", "Colors run", "bar", { bar: "From low to high notes", level: "With the level", height: "Along the height" }, { group: "Colors" }),
  number("fade", "Fades towards the foot", 0, 0, 1, { group: "Colors" }),
  number("reflection", "Reflection", 0, 0, 1, { group: "Colors", show_if: { key: "layout", values: ["vertical"] } }),
  boolean("peaks", "Peaks stay for a moment", false, { group: "Peaks" }),
  color("peak_color", "Color of the peaks", "palette:text", PEAKS),
  number("peak_hold", "They stay", 0.5, 0, 4, { ...PEAKS, unit: "s" }),
  number("peak_fall", "They fall in", 1.4, 0.1, 6, { ...PEAKS, unit: "s" }),
  number("trails", "Trails", 0, 0, 1, { group: "Peaks", help: "A faint copy that falls more slowly" }),
  number("radius", "Size of the circle", 0.4, 0.05, 0.95, { ...CIRCLE, flash: 0.1 }),
  number("arc", "Part of the circle", 360, 30, 360, { ...CIRCLE, unit: "°" }),
  number("spin", "Turns", 0, -20, 20, { ...CIRCLE, unit: "/min", step: 0.5 }),
  band("range", "Frequencies", 30, 16_000, { group: "Reaction", advanced: true }),
  choice("scale", "Spread", "log", { log: "By octave", bark: "As the ear divides them", linear: "By Hz" }, REACT),
  number("sensitivity", "Sensitivity", 0, -24, 24, { ...REACT, unit: "dB", flash: 0.3 }),
  number("tilt", "More of the high notes", 3, 0, 9, { ...REACT, unit: "dB/oct" }),
  number("floor", "Hides quiet sounds", 0.25, 0, 0.8, REACT),
  number("fall", "Falls back in", 0.8, 0.05, 3, { ...REACT, unit: "s", animatable: false }),
  number("smoothing", "Smoothing", 0.02, 0, 0.5, { ...REACT, unit: "s", animatable: false }),
  number("blend", "Flows into its neighbors", 0, 0, 1, REACT),
  boolean("ranges", "Colors and strength per range", false, { group: "Frequency ranges", advanced: true }),
  band("r1", "Range 1", 30, 150, RANGE),
  color("r1_color", "Its color", "palette:0", RANGE),
  number("r1_gain", "Its strength", 1, 0, 2, { ...RANGE, unit: "×" }),
  band("r2", "Range 2", 150, 700, RANGE),
  color("r2_color", "Its color", "palette:1", RANGE),
  number("r2_gain", "Its strength", 1, 0, 2, { ...RANGE, unit: "×" }),
  band("r3", "Range 3", 700, 4000, RANGE),
  color("r3_color", "Its color", "palette:2", RANGE),
  number("r3_gain", "Its strength", 1, 0, 2, { ...RANGE, unit: "×" }),
  band("r4", "Range 4", 4000, 16_000, RANGE),
  color("r4_color", "Its color", "palette:3", RANGE),
  number("r4_gain", "Its strength", 1, 0, 2, { ...RANGE, unit: "×" }),
] as const;

export const spectrum: LayerEntry = {
  spec: {
    type: "spectrum",
    label: "Spectrum",
    help: "How loud each range of frequencies is: bars, blocks, a line or an area",
    group: "spectrum",
    backends: ["webgl2", "canvas2d", "lite"],
    flashing: "none",
    motion: "medium",
    cost: 10,
    coverage: 0.4,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: ({ stereo }) => ({ spectrum: true, levels: true, stereo: stereo !== undefined && stereo !== "mix" }),
  load: () => import("./layer"),
};
