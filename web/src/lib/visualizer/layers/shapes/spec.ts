import type { LayerEntry, LayerLink, LayerSpec } from "../../scene/definitions";
import { boolean, choice, gradient, integer, number } from "../../scene/schema";

const SHAPE = "Shape";
const COPIES = "Copies";
const MOVE = "Movement";
const LOOK = "Look";
const when = (key: string, ...values: string[]) => ({ show_if: { key, values } });
const OUTLINES = { circle: "Circle", polygon: "Polygon", star: "Star", flower: "Flower" };

export const PARAMS = [
  choice("shape", "Shape", "polygon", { ...OUTLINES, arc: "Arc", line: "Line" }, { group: SHAPE }),
  integer("sides", "Corners", 6, 3, 12, { help: "Points of a star, petals of a flower", group: SHAPE, ...when("shape", "polygon", "star", "flower") }),
  number("inner", "Depth", 0.5, 0.1, 0.95, { help: "How far in a star or flower reaches", group: SHAPE, ...when("shape", "star", "flower") }),
  number("sweep", "Length of the arc", 270, 10, 360, { unit: "°", step: 1, group: SHAPE, ...when("shape", "arc") }),
  choice("morph_to", "Changes into", "none", { none: "Nothing", ...OUTLINES }, { help: "Between closed shapes", group: SHAPE }),
  number("morph", "How far", 0, 0, 1, { group: SHAPE, ...when("morph_to", ...Object.keys(OUTLINES)) }),
  number("jitter", "Moves with the sound", 0, 0, 1, { help: "The outline follows the waveform", group: SHAPE }),
  choice("repeat", "Copies", "one", { one: "Just one", circle: "In a circle", grid: "In a grid", rings: "One inside the other", ripples: "Ripples" }, { group: COPIES }),
  integer("copies", "How many", 8, 1, 48, { help: "Columns of a grid", group: COPIES, ...when("repeat", "circle", "grid", "rings") }),
  number("radius", "Reach", 0.55, 0, 1.5, { help: "Of the circle, the rings, the ripples", group: COPIES, ...when("repeat", "circle", "rings", "ripples") }),
  number("twist", "Twist", 0, -45, 45, { unit: "°", step: 1, help: "Each copy turned more than the last", group: COPIES }),
  number("every", "A ripple every", 2, 0.25, 8, { unit: "s", group: COPIES, ...when("repeat", "ripples") }),
  boolean("on_beat", "And on beats", true, { group: COPIES, ...when("repeat", "ripples") }),
  number("life", "Ripples last", 3, 0.5, 8, { unit: "s", group: COPIES, ...when("repeat", "ripples") }),
  number("x", "Sideways", 0, -1.5, 1.5, { group: MOVE }),
  number("y", "Up and down", 0, -1.5, 1.5, { group: MOVE }),
  number("turn", "Turning", 6, -180, 180, { unit: "°/s", step: 1, group: MOVE }),
  number("spin", "Each turns", 0, -360, 360, { unit: "°/s", step: 1, group: MOVE }),
  number("wave", "Wave", 0, 0, 1, { help: "Copies grow and shrink one after the other", group: MOVE }),
  number("wave_speed", "Speed of the wave", 0.5, 0, 4, { unit: "/s", group: MOVE, advanced: true }),
  number("size", "Size", 0.35, 0.01, 2, { flash: 0.3, group: LOOK }),
  number("line", "Line", 1.2, 0, 10, { unit: "%", help: "0 draws no outline", group: LOOK }),
  number("fill", "Filled", 0, 0, 1, { flash: 0.3, group: LOOK }),
  number("glow", "Glow", 0.4, 0, 1, { flash: 0.15, group: LOOK }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { help: "From the first copy to the last", group: LOOK }),
  number("brightness", "Brightness", 1, 0, 2, { flash: 0.5, group: LOOK }),
  choice("mix", "Together", "light", { light: "Add up as light", paint: "Cover each other" }, { group: LOOK }),
] as const;

export const LINKS: readonly LayerLink[] = [
  { id: "bass_size", label: "Bass → size", mappings: [{ source: "bass", param: "size", mode: "multiply", min: 1, max: 1.35, attack: 80, release: 400 }] },
  { id: "mid_morph", label: "Middle → change shape", mappings: [{ source: "mid", param: "morph", min: 0, max: 1, attack: 250, release: 900 }] },
  { id: "treble_jitter", label: "Treble → outline moves", mappings: [{ source: "treble", param: "jitter", min: 0, max: 0.5, attack: 60, release: 300 }] },
];

export const shapes: LayerEntry = {
  spec: {
    type: "shapes",
    label: "Shapes",
    help: "Polygons, stars, rings, arcs and lines, alone or repeated",
    group: "geometry",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 4,
    coverage: 0.3,
    params: PARAMS,
    links: LINKS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ waveform: true, tempo: p.repeat === "ripples" && p.on_beat !== false }),
  load: () => import("./layer"),
};
