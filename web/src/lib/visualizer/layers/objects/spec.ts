import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, gradient, integer, number } from "../../scene/schema";

export const PARAMS = [
  choice("shape", "Shape", "sphere", { sphere: "Ball", box: "Box", torus: "Ring", prism: "Prism", star: "Star" }),
  choice("arrangement", "Arranged", "ring", { single: "One", ring: "In a ring", sphere: "As a ball", helix: "As a spiral", grid: "On a grid" }),
  integer("count", "How many", 24, 2, 200, { show_if: { key: "arrangement", values: ["ring", "sphere", "helix", "grid"] } }),
  boolean("middle", "A large one in the middle", false, { show_if: { key: "arrangement", values: ["ring", "sphere", "helix"] } }),
  number("size", "Size", 1, 0.2, 2, { unit: "×", flash: 0.2 }),
  choice("react", "Moved by", "spectrum", { spectrum: "The frequencies", waveform: "The waveform", none: "Nothing" }),
  number("amount", "How much", 0.5, 0, 1, { flash: 0.15 }),
  choice("material", "Surface", "glossy", { matte: "Matte", glossy: "Glossy", metal: "Metal", glass: "Glass", glow: "Glowing" }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"]),
  number("spin", "Turning", 0.3, -2, 2),
  boolean("cover", "The cover on them", false),
  boolean("floor", "Floor with shadow", false),
] as const;

export const objects: LayerEntry = {
  spec: {
    type: "objects",
    label: "Solids",
    help: "Balls, boxes, rings or stars in space, moved by the music",
    group: "3d",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 20,
    coverage: 0.5,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => (p.react === "waveform" ? { levels: true, waveform: true } : { levels: true, spectrum: p.react !== "none" }),
  load: () => import("./layer"),
};
