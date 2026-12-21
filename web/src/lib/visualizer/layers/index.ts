/**
 * Every layer type. To add one: a folder with `spec.ts` (what it is and can be set to) and `layer.ts` (how it draws),
 * and one line in the list, under its heading. Only `spec.ts` is loaded with the engine.
 */
import type { LayerEntry } from "../scene/definitions";
import { aurora } from "./aurora/spec";
import { gradient } from "./gradient/spec";
import { lyrics } from "./lyrics/spec";
import { shader } from "./shader/spec";
import { spectrum } from "./spectrum/spec";
import { artwork } from "./artwork/spec";
import { backdrop } from "./backdrop/spec";
import { clock } from "./clock/spec";
import { image } from "./image/spec";
import { text } from "./text/spec";
import { trackInfo } from "./track-info/spec";
import { video } from "./video/spec";

export const LAYERS: readonly LayerEntry[] = [
  // Background
  gradient,
  backdrop,
  // Spectrum and waveform
  spectrum,
  // Particles

  // Geometry

  // Fluid

  // Shaders
  aurora,
  shader,
  // 3D

  // Artwork
  artwork,
  image,

  // Text and lyrics
  text,
  trackInfo,
  clock,
  lyrics,

  // Video
  video,

  // MilkDrop
];
