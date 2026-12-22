import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { number } from "../../scene/schema";

export const PARAMS = [
  number("blur", "Blur", 0.6, 0, 1, { animatable: false }),
  number("flow", "Colors flow", 0.5, 0, 1),
  number("drift", "Drifts", 0.4, 0, 1),
  number("parallax", "Depth behind the cover", 0, 0, 1, { help: "Moves a little as the pointer moves or the view wanders, less than a cover that floats in front" }),
  number("zoom", "Enlarged", 1.3, 1, 4, { unit: "×" }),
  number("brightness", "Brightness", 0.5, 0, 1, { flash: 0.6, help: "Light and dark covers come out equally bright" }),
  number("saturation", "Color", 1.1, 0, 2, { flash: 0.05 }),
  number("tint", "Colors of the palette", 0, 0, 1, { flash: 0.05 }),
  number("vignette", "Darker edges", 0.4, 0, 1),
  number("react", "Swells with the bass", 0.3, 0, 1),
] as const;

export const backdrop: LayerEntry = {
  spec: {
    type: "backdrop",
    label: "Blurred cover",
    help: "The song’s cover, large and soft, behind everything else",
    group: "background",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 6,
    coverage: 1,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({ levels: true }),
  load: () => import("./layer"),
};
