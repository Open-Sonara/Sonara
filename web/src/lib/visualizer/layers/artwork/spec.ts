import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, color, gradient, integer, number } from "../../scene/schema";
import { place } from "../../scene/words";

const discs = { key: "style", values: ["vinyl", "record", "cd"] };
const square = { key: "style", values: ["square"] };
const ringed = { key: "ring", values: ["bars", "line"] };

export const PARAMS = [
  choice("style", "The cover as", "square", { square: "A square", circle: "A circle", vinyl: "A record’s label", record: "A record in its sleeve", cd: "A CD" }),
  place("center"),
  number("size", "Size", 0.62, 0.1, 1.1, { flash: 0.1 }),
  number("rounding", "Round corners", 0.08, 0, 1, { show_if: square }),
  choice("change", "The next one comes", "fade", { fade: "Slowly over it", flip: "On the back", slide: "From the side", pieces: "In pieces" }),
  number("turn", "Turns per minute", 33.3, 0, 60, { show_if: { key: "style", values: ["circle", "vinyl", "record", "cd"] } }),
  number("pulse", "Beats with the bass", 0.35, 0, 1),
  number("tilt", "Sways in space", 0.3, 0, 1),
  number("parallax", "Floats in front", 0, 0, 1, { help: "Moves more than what’s behind it as the pointer moves or the view wanders: depth" }),
  integer("pieces", "Pieces along a side", 1, 1, 12, { show_if: square, help: "They rise with the music" }),
  number("lift", "How far pieces rise", 0.5, 0, 1, { show_if: square, advanced: true }),
  choice("ring", "Around it", "none", { none: "Nothing", bars: "Bars", line: "A line" }),
  number("ring_length", "Length of the bars", 0.3, 0.05, 0.8, { show_if: ringed }),
  gradient("ring_colors", "Colors around it", ["palette:0", "palette:1", "palette:2"], { show_if: ringed }),
  number("glow", "Light in the cover’s colors", 0.5, 0, 1, { flash: 0.15 }),
  number("reflection", "Mirror image", 0, 0, 1),
  number("label", "Size of the label", 0.38, 0.25, 1, { show_if: { key: "style", values: ["vinyl", "record"] } }),
  color("disc", "Color of the disc", "#0d0d10", { show_if: discs, advanced: true }),
  number("shine", "Light on the disc", 1, 0, 2, { show_if: discs, flash: 0.05 }),
  boolean("arm", "Tone arm that shows how far the song is", false, { show_if: { key: "style", values: ["vinyl"] } }),
  boolean("still", "Stands still", false),
  choice("when", "Shown", "always", { always: "All the time", no_video: "While there’s no video" }, { advanced: true }),
] as const;

export const artwork: LayerEntry = {
  spec: {
    type: "artwork",
    label: "Cover",
    help: "The song’s cover as a picture, a record or a CD, with light and a spectrum around it",
    group: "artwork",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 8,
    coverage: 0.35,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ levels: true, spectrum: p.ring !== "none" || (p.pieces as number) > 1 }),
  load: () => import("./layer"),
};
