import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, gradient, integer, number } from "../../scene/schema";

export const PARAMS = [
  choice("shape", "Shape", "field", { field: "All around", sphere: "A ball", disc: "A turning spiral", fountain: "A fountain" }),
  integer("count", "How many", 6000, 100, 60000, { help: "Fewer at lower quality" }),
  number("size", "Size", 1, 0.2, 4, { unit: "×", flash: 0.2 }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"]),
  number("spread", "Spread", 1, 0.3, 3, { unit: "×" }),
  number("speed", "Movement", 1, 0, 3, { unit: "×" }),
  number("react", "Moved by the music", 0.6, 0, 1, { flash: 0.3 }),
  number("twinkle", "Twinkle", 0.4, 0, 1, { flash: 0.1 }),
  number("brightness", "Brightness", 1, 0.1, 2, { flash: 0.3 }),
] as const;

export const particles3d: LayerEntry = {
  spec: {
    type: "particles3d",
    label: "Particles in space",
    help: "Specks of light around the camera, in a ball, a spiral or a fountain",
    group: "3d",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 15,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({ levels: true, spectrum: true }),
  load: () => import("./layer"),
};
