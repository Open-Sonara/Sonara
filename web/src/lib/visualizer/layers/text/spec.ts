import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, integer, number, text as words } from "../../scene/schema";
import { font, ink, place, plate, shadow, weight } from "../../scene/words";

export const PARAMS = [
  choice("content", "Shows", "title", { title: "Title", artist: "Artists", album: "Album", year: "Year", genre: "Genre", next: "Next song", own: "Text of your own" }),
  words("text", "Text", "{title} by {artist}", { help: "{title}, {artist}, {album}, {year}, {genre} and {next} are filled in", show_if: { key: "content", values: ["own"] } }),
  number("size", "Size", 0.1, 0.02, 0.5, { animatable: false }),
  place("center"),
  font("heading"),
  weight(700),
  ink(),
  number("width", "Widest line", 0.9, 0.1, 1, { animatable: false, advanced: true }),
  integer("rows", "Lines at most", 2, 1, 6, { advanced: true }),
  number("spacing", "Between letters", 0, -0.05, 0.5, { animatable: false, advanced: true }),
  boolean("upper", "Capitals", false, { advanced: true }),
  choice("change", "New text comes", "rise", { rise: "From below", fade: "Softly", cut: "At once" }, { advanced: true }),
  shadow(),
  plate(),
] as const;

export const text: LayerEntry = {
  spec: {
    type: "text",
    label: "Text",
    help: "The title, the artists, or words of your own",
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
