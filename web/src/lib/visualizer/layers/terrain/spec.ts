import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, gradient, number } from "../../scene/schema";

export const PARAMS = [
  choice("style", "Drawn as", "lines", { lines: "Lines", land: "Land", points: "Points" }),
  gradient("colors", "Colors, low to high", ["palette:0", "palette:1", "palette:2"]),
  gradient("sky", "Sky, horizon to top", ["palette:3", "palette:bg"]),
  number("mountains", "Mountains", 0.5, 0, 1),
  number("music", "Shaped by the music", 0.6, 0, 1, { help: "Each moment's frequencies become a ridge that comes closer" }),
  number("speed", "Land moves", 1, 0, 3, { unit: "×" }),
  number("glow", "Glow", 0.5, 0, 1, { flash: 0.3 }),
  number("sun", "Sun", 0.7, 0, 1, { flash: 0.2 }),
  number("water", "Water", 0, 0, 1, { help: "0 = none" }),
] as const;

export const terrain: LayerEntry = {
  spec: {
    type: "terrain",
    label: "Landscape",
    help: "Land that comes toward you, shaped by the music",
    group: "3d",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 35,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ levels: true, spectrum: Number(p.music) > 0 }),
  load: () => import("./layer"),
};
