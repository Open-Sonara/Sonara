import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, gradient, number } from "../../scene/schema";

export const PARAMS = [
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"]),
  choice("texture", "Walls", "noise", { noise: "Flowing", bands: "Bands of color", cover: "The cover" }),
  choice("shape", "Shape", "round", { round: "Round", hexagon: "Six sides", square: "Square" }),
  number("width", "Width", 1, 0.5, 2, { unit: "×" }),
  number("rings", "Rings of light", 0.6, 0, 1, { flash: 0.25 }),
  number("music", "Walls follow the music", 0.6, 0, 1),
  number("twist", "Twist", 0.2, -1, 1),
] as const;

export const tunnel: LayerEntry = {
  spec: {
    type: "tunnel",
    label: "Tunnel in 3D",
    help: "A tube that bends ahead; its walls and rings follow the music. Best with the camera following a curve",
    group: "3d",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 30,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ levels: true, spectrum: Number(p.music) > 0 || Number(p.rings) > 0 }),
  load: () => import("./layer"),
};
