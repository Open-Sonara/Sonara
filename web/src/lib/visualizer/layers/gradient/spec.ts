import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { choice, gradient as stops, number } from "../../scene/schema";

export const PARAMS = [
  choice("shape", "Shape", "clouds", { clouds: "Soft clouds", linear: "From side to side", radial: "From the center" }),
  stops("colors", "Colors", ["palette:bg", "palette:0", "palette:1"]),
  number("brightness", "Brightness", 0.8, 0, 1, { flash: 1 }),
  number("angle", "Direction", 90, 0, 360, { unit: "°", step: 1, show_if: { key: "shape", values: ["linear"] } }),
  number("scale", "Size of the shapes", 1, 0.3, 3, { unit: "×", flash: 0.15 }),
  number("spread", "Mix of the colors", 0.5, 0, 1, { flash: 0.4, help: "Low keeps more of the first color" }),
  number("speed", "Movement", 0.3, 0, 2, { unit: "×" }),
] as const;

export const gradient: LayerEntry = {
  spec: {
    type: "gradient",
    label: "Color field",
    help: "Soft colors that drift slowly. Good as the lowest layer",
    group: "background",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 8,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
