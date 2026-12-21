import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, number } from "../../scene/schema";
import { font, ink, place, plate, shadow } from "../../scene/words";

export const PARAMS = [
  place("bottom_left"),
  number("size", "Size", 0.075, 0.03, 0.25, { animatable: false, help: "Of the title" }),
  choice("when", "Shown", "always", { always: "All the time", change: "When a song starts" }),
  number("stay", "For", 8, 2, 60, { unit: "s", step: 1, animatable: false, show_if: { key: "when", values: ["change"] } }),
  boolean("cover", "Small cover", false),
  boolean("album", "Album and year", true),
  boolean("progress", "Line that shows how far it is", false),
  font("heading"),
  ink(),
  shadow(),
  plate(),
] as const;

export const trackInfo: LayerEntry = {
  spec: {
    type: "track-info",
    label: "Song",
    help: "Title, artists and album, ready made",
    group: "text",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 3,
    coverage: 0.1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
