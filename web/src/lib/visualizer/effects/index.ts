/** Every effect: a folder with `spec.ts` and `effect.ts`, and one line here. */
import type { EffectEntry } from "../scene/definitions";
import { bloom } from "./bloom/spec";

export const EFFECTS: readonly EffectEntry[] = [
  // Light
  bloom,
  // Color

  // Lens and distortion

  // Time

  // Retro
];
