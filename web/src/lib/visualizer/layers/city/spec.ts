import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { color, gradient, number } from "../../scene/schema";

export const PARAMS = [
  gradient("colors", "Neon colors", ["palette:0", "palette:1", "palette:2"]),
  color("windows", "Windows", "palette:text"),
  gradient("sky", "Sky, horizon to top", ["palette:1", "palette:bg"]),
  number("height", "Towers", 0.5, 0, 1),
  number("lit", "Lit windows", 0.5, 0, 1, { flash: 0.2 }),
  number("music", "Windows follow the music", 0.7, 0, 1),
  number("neon", "Neon", 0.6, 0, 1, { flash: 0.2 }),
  number("traffic", "Traffic", 0.6, 0, 1),
  number("rain", "Rain", 0, 0, 1),
  number("fog", "Fog", 0.5, 0, 1),
] as const;

export const city: LayerEntry = {
  spec: {
    type: "city",
    label: "City",
    help: "Streets and towers at night; windows light up with the music",
    group: "3d",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 40,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ levels: true, spectrum: Number(p.music) > 0 }),
  load: () => import("./layer"),
};
