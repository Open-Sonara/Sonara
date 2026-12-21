/**
 * Every layer type. To add one: a folder with `spec.ts` (what it is and can be set to) and `layer.ts` (how it draws),
 * and one line in the list, under its heading. Only `spec.ts` is loaded with the engine.
 */
import type { LayerEntry } from "../scene/definitions";
import { artwork } from "./artwork/spec";
import { aurora } from "./aurora/spec";
import { backdrop } from "./backdrop/spec";
import { clock } from "./clock/spec";
import { fluid } from "./fluid/spec";
import { gradient } from "./gradient/spec";
import { image } from "./image/spec";
import { lyrics } from "./lyrics/spec";
import { meters } from "./meters/spec";
import { milkdrop } from "./milkdrop/spec";
import { particles } from "./particles/spec";
import { shader } from "./shader/spec";
import { shapes } from "./shapes/spec";
import { spectrogram } from "./spectrogram/spec";
import { spectrum } from "./spectrum/spec";
import { text } from "./text/spec";
import { trackInfo } from "./track-info/spec";
import { video } from "./video/spec";
import { waveform } from "./waveform/spec";

export const LAYERS: readonly LayerEntry[] = [
  // Background
  gradient,
  backdrop,
  // Spectrum and waveform
  spectrum,
  waveform,
  spectrogram,
  meters,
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
  milkdrop,
];
