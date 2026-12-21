import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { image as picture, number } from "../../scene/schema";
import { place } from "../../scene/words";

export const PARAMS = [
  picture("image", "Image", ""),
  place("center"),
  number("size", "Size", 0.5, 0.02, 1, { help: "Of the picture’s shorter side", flash: 0.2 }),
  number("fill", "Fills the picture", 0, 0, 1, { help: "1: from edge to edge, the rest is cut off", flash: 0.3 }),
  number("rounding", "Round corners", 0, 0, 1),
] as const;

export const image: LayerEntry = {
  spec: {
    type: "image",
    label: "Image",
    help: "A picture of your own: a logo, a frame, a photo",
    group: "other",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 3,
    coverage: 0.3,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
