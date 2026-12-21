import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";
import { place } from "../../scene/words";

const framed = { key: "fit", values: ["whole"] };

export const PARAMS = [
  choice("fit", "Shown", "whole", { whole: "All of it, in its own shape", fill: "Over the whole picture, cut off at two sides" }),
  { ...place("center"), show_if: framed },
  number("size", "Size", 0.9, 0.1, 1, { show_if: framed, flash: 0.1 }),
  number("rounding", "Round corners", 0.05, 0, 1, { show_if: framed }),
  number("around", "Light around it", 0.6, 0, 1, { show_if: framed, flash: 0.2, help: "In the colors of the video" }),
  number("feather", "Soft edges", 0, 0, 1),
  number("zoom", "Enlarged", 1, 1, 3, { unit: "×" }),
  number("brightness", "Brightness", 1, 0, 1.5, { flash: 0.7 }),
  number("contrast", "Contrast", 1, 0.5, 1.5, { flash: 0.1, advanced: true }),
  number("saturation", "Color", 1, 0, 2, { flash: 0.05 }),
  number("tint", "Colors of the palette", 0, 0, 1, { flash: 0.05 }),
  choice("without", "Without a video", "cover", { cover: "The cover", nothing: "Nothing" }),
] as const;

export const video: LayerEntry = {
  spec: {
    type: "video",
    label: "Music video",
    help: "The song’s own video, when it’s a file; players of other sites always stand beside the picture",
    group: "video",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 10,
    coverage: 0.7,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
