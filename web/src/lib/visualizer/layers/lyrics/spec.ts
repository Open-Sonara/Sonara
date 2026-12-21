import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, number } from "../../scene/schema";
import { font, ink, place, plate, shadow, weight } from "../../scene/words";

export const PARAMS = [
  choice("style", "Shown as", "scroll", {
    scroll: "All lines, moving up",
    karaoke: "Two lines to sing along",
    lines: "One line after the other",
    float: "Lines that float away",
    big: "Large words that fill the picture",
    subtitle: "Subtitles",
    space: "Lines that lie in space",
  }),
  place("center"),
  number("size", "Size", 0.085, 0.03, 0.25, { animatable: false }),
  font("heading"),
  weight(700),
  ink("color", "Not sung yet"),
  number("dim", "How strong that is", 0.38, 0.1, 1, { flash: 0.05 }),
  ink("highlight", "Sung"),
  number("glow", "Light around what’s sung", 0.25, 0, 1, { flash: 0.05 }),
  number("offset", "Later", 0, -5, 5, { unit: "s", advanced: true, animatable: false, help: "On top of the song’s own setting" }),
  shadow(0.35),
  plate(),
  choice("without", "Without lyrics", "title", { title: "Title and artists", nothing: "Nothing" }),
] as const;

export const lyrics: LayerEntry = {
  spec: {
    type: "lyrics",
    label: "Lyrics",
    help: "The song’s words in time: karaoke, scrolling, large words or subtitles",
    group: "text",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 5,
    coverage: 0.25,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
