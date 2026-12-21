/**
 * Every layer type. To add one: a folder with `spec.ts` (what it is and can be set to) and `layer.ts` (how it draws),
 * and one line in the list, under its heading. Only `spec.ts` is loaded with the engine.
 */
import type { LayerEntry } from "../scene/definitions";
import { aurora } from "./aurora/spec";
import { fluid } from "./fluid/spec";
import { gradient } from "./gradient/spec";
import { particles } from "./particles/spec";
import { shader } from "./shader/spec";
import { shapes } from "./shapes/spec";
import { spectrum } from "./spectrum/spec";

export const LAYERS: readonly LayerEntry[] = [
  // Background
  gradient,
  // Spectrum and waveform
  spectrum,
  // Particles
  particles,
  // Geometry
  shapes,
  // Fluid
  fluid,
  // Shaders
  aurora,
  shader,
  // 3D

  // Artwork

  // Text and lyrics

  // Video

  // MilkDrop
];
