/**
 * Every layer type. To add one: a folder with `spec.ts` (what it is and can be set to) and `layer.ts` (how it draws),
 * and one line in the list, under its heading. Only `spec.ts` is loaded with the engine.
 */
import type { LayerEntry } from "../scene/definitions";
import { aurora } from "./aurora/spec";
import { city } from "./city/spec";
import { gradient } from "./gradient/spec";
import { objects } from "./objects/spec";
import { particles3d } from "./particles3d/spec";
import { shader } from "./shader/spec";
import { spectrum } from "./spectrum/spec";
import { terrain } from "./terrain/spec";
import { tunnel } from "./tunnel/spec";

export const LAYERS: readonly LayerEntry[] = [
  // Background
  gradient,
  // Spectrum and waveform
  spectrum,
  // Particles

  // Geometry

  // Fluid

  // Shaders
  aurora,
  shader,
  // 3D
  terrain,
  city,
  tunnel,
  objects,
  particles3d,

  // Artwork

  // Text and lyrics

  // Video

  // MilkDrop
];
