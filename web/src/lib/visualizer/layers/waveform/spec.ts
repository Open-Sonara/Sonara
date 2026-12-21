import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, gradient, integer, number } from "../../scene/schema";

const DRAWN = { group: "Shape", show_if: { key: "layout", values: ["line", "circle"] } };
const CIRCLE = { group: "Circle", show_if: { key: "layout", values: ["circle"] } };
const XY = { group: "Shape", show_if: { key: "layout", values: ["xy"] } };
const REACT = { group: "Reaction", advanced: true };

export const PARAMS = [
  choice("layout", "Layout", "line", { line: "Across", circle: "In a circle", xy: "Left against right (X/Y)" }, { group: "Shape" }),
  choice("style", "Drawn as", "line", { line: "Line", filled: "Filled", mirrored: "Mirrored", dots: "Dots" }, DRAWN),
  choice("stereo", "Left and right", "mix", { mix: "Together", lanes: "One above the other", overlay: "On top of each other" }, DRAWN),
  number("height", "Height", 0.5, 0, 1, { flash: 0.15, group: "Shape" }),
  number("thickness", "Line width", 4, 0.5, 40, { step: 0.5, group: "Shape", help: "In thousandths of the picture’s height" }),
  integer("dots", "Dots", 96, 16, 256, { group: "Shape", show_if: { key: "style", values: ["dots"] } }),
  boolean("upright", "Mono stands upright", true, XY),
  number("grid", "Grid", 0, 0, 1, { group: "Shape", show_if: { key: "layout", values: ["line", "xy"] }, help: "Divisions as on the glass of an oscilloscope" }),
  number("glow", "Glow", 0.5, 0, 1, { flash: 0.1, group: "Light" }),
  boolean("beam", "Like an electron beam", false, { group: "Light", help: "Brighter where the line moves slowly" }),
  number("afterglow", "Afterglow", 0, 0, 1, { group: "Light" }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { group: "Light" }),
  choice("color_by", "Colors run", "along", { along: "Along the line", height: "With the height" }, { group: "Light" }),
  number("radius", "Size of the circle", 0.5, 0.05, 0.95, { ...CIRCLE, flash: 0.05 }),
  number("spin", "Turns", 0, -20, 20, { ...CIRCLE, unit: "/min", step: 0.5 }),
  number("span", "Shows", 22, 4, 42, { ...REACT, unit: "ms" }),
  boolean("trigger", "Stands still", true, { ...REACT, help: "Starts each picture where the wave rises" }),
  boolean("auto", "Quiet songs as large as loud ones", true, REACT),
  number("smooth", "Smooths the line", 0.1, 0, 1, REACT),
] as const;

export const waveform: LayerEntry = {
  spec: {
    type: "waveform",
    label: "Waveform",
    help: "The shape of the sound itself, as on an oscilloscope",
    group: "waveform",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 10,
    coverage: 0.3,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: ({ stereo, layout }) => ({ waveform: true, levels: true, stereo: layout === "xy" || (stereo !== undefined && stereo !== "mix") }),
  load: () => import("./layer"),
};
