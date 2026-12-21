import type { EffectEntry, EffectSpec } from "../../scene/definitions";
import { color, number } from "../../scene/schema";

export const PARAMS = [
  number("brightness", "Brightness", 1, 0.3, 2, { flash: 1 }),
  number("contrast", "Contrast", 1.1, 0.5, 2, { flash: 0.4 }),
  number("saturation", "Saturation", 1.15, 0, 2),
  number("warmth", "Warmth", 0, -1, 1),
  number("fade", "Pale blacks", 0, 0, 1, { flash: 0.15 }),
  color("tone", "Tone", "palette:0"),
  number("tone_amount", "Strength of the tone", 0, 0, 1, { flash: 0.1 }),
] as const;

export const colorGrade: EffectEntry = {
  spec: {
    type: "color_grade",
    label: "Colors",
    help: "Brightness, contrast, saturation and tone",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "still",
    cost: 3,
    params: PARAMS,
  } satisfies EffectSpec<typeof PARAMS>,
  load: () => import("./effect"),
};
