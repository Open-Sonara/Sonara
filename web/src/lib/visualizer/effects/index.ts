/** Every effect: a folder with `spec.ts` and `effect.ts`, and one line here. */
import type { EffectEntry } from "../scene/definitions";
import { bloom } from "./bloom/spec";
import { blur } from "./blur/spec";
import { chromatic } from "./chromatic/spec";
import { colorGrade } from "./color_grade/spec";
import { crt } from "./crt/spec";
import { edgeGlow } from "./edge_glow/spec";
import { feedback } from "./feedback/spec";
import { grain } from "./grain/spec";
import { hueShift } from "./hue_shift/spec";
import { kaleidoscope } from "./kaleidoscope/spec";
import { lightRays } from "./light_rays/spec";
import { mirror } from "./mirror/spec";
import { pixelate } from "./pixelate/spec";
import { posterize } from "./posterize/spec";
import { vignette } from "./vignette/spec";

export const EFFECTS: readonly EffectEntry[] = [
  // Light
  bloom,
  lightRays,
  edgeGlow,
  // Color
  colorGrade,
  hueShift,
  vignette,
  posterize,
  // Lens and distortion
  blur,
  chromatic,
  mirror,
  kaleidoscope,
  // Time
  feedback,
  // Retro
  crt,
  pixelate,
  grain,
];
