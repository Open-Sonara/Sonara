/**
 * The preset document (`*.sonara-visualizer.json`, format "sonara.visualizer.preset", version 1) and the timeline
 * document. Data only: the one place for code is a `code` parameter of a shader layer. Whatever comes from outside goes
 * through normalize.ts before anything here can be relied on.
 */
import type { Basis } from "../analysis/frame";
import type { BandRange, ParamValue, ParamValues } from "./schema";

export const PRESET_FORMAT = "sonara.visualizer.preset";
export const PRESET_VERSION = 1;
export const TIMELINE_FORMAT = "sonara.visualizer.timeline";
export const TIMELINE_VERSION = 1;

/** How much the picture may flash and move, worst first in FLASHING / MOTIONS order. */
export type Flashing = "none" | "mild" | "strong";
export type Motion = "still" | "low" | "medium" | "high";
export const FLASHING: readonly Flashing[] = ["none", "mild", "strong"];
export const MOTIONS: readonly Motion[] = ["still", "low", "medium", "high"];

export type Backend = "webgl2" | "canvas2d" | "lite";

export interface PresetDocument {
  format: typeof PRESET_FORMAT;
  version: typeof PRESET_VERSION;
  meta: PresetMeta;
  accessibility: { flashing: Flashing; motion: Motion; note?: string };
  scene: Scene;
  /** What somebody sees who doesn't open an editor: at most 12. */
  controls: Control[];
  /** Drawn where WebGL 2 is missing. Without it, layers that need WebGL 2 are left out and the stage says which. */
  fallback?: Scene;
  /** Images inside the file. In the app they are files on the server (`asset:<uuid>`), and this list is empty. */
  assets?: Asset[];
}

export interface PresetMeta {
  name: string;
  description: string;
  author: string;
  /** "1.0.0" */
  version: string;
  /** SPDX id or words; empty = not said. */
  license: string;
  category: string;
  tags: string[];
  homepage?: string;
  based_on?: { name: string; author: string };
}

export interface Scene {
  background: { color: string };
  /** Bottom to top. */
  layers: Layer[];
  /** Over the whole picture, in order. */
  effects: Effect[];
  /** For 3D layers; keys from the catalog's camera list. */
  camera?: ParamValues;
  palette: PaletteSpec;
  mappings: Mapping[];
  graph?: Graph;
  /** How this preset comes in when nothing else says so. */
  transition?: TransitionSpec;
  /** 0.1–3, everything that moves by itself. */
  speed: number;
}

export interface Transform {
  /** −1.5…1.5: from the center; 1 = the right edge / the top edge. */
  x: number;
  y: number;
  scale: number;
  /** Width against height, 1 = as it is. */
  stretch: number;
  /** Degrees, clockwise. */
  rotation: number;
}

export interface Mask {
  type: "circle" | "rounded" | "gradient" | "artwork" | "layer";
  /** For "layer": whose opacity is taken. */
  layer?: string;
  /** 0–1 of the picture's shorter side. */
  size: number;
  /** 0–1: how soft the edge is. */
  feather: number;
  invert: boolean;
}

export interface Layer {
  id: string;
  type: string;
  name?: string;
  visible: boolean;
  opacity: number;
  blend: string;
  transform: Transform;
  mask?: Mask;
  params: ParamValues;
  /** On this layer alone, at most 2. */
  effects?: Effect[];
}

export interface Effect {
  type: string;
  enabled: boolean;
  params: ParamValues;
}

/** Moves one number of the scene by something in the music. */
export interface Mapping {
  id: string;
  enabled: boolean;
  /** Of the catalog's sources: "bass", "beat", "band" … */
  source: string;
  /** For "band". */
  band?: BandRange;
  /** "layers.<id>.params.<key>", "layers.<id>.opacity", "layers.<id>.transform.<key>", "layers.<id>.effects.<n>.<key>",
   *  "effects.<n>.<key>", "camera.<key>", "palette.shift", "scene.speed". */
  target: string;
  mode: "set" | "add" | "multiply";
  /** The target's value (or what is added / multiplied by) at silence and at full level. */
  min: number;
  max: number;
  /** 0–4, before the threshold. */
  sensitivity: number;
  /** 0–0.95: below it nothing happens. */
  threshold: number;
  invert: boolean;
  curve: string;
  /** Milliseconds to follow up and down. */
  attack: number;
  release: number;
}

export interface PaletteSpec {
  /** "preset" = the colors here; "artwork", "theme" … replace them when there are any. */
  source: string;
  /** 2–6 "#rrggbb". */
  colors: string[];
  background: string;
  text: string;
  behavior: string;
  /** Turns of the palette per minute ("rotate"), or steps per beat × 1/6 ("beat"), 0–1. */
  speed: number;
  /** 0–1: where in the palette the first color starts. */
  shift: number;
  monochrome: boolean;
  /** "high": far apart, for people who need it. */
  contrast: "normal" | "high";
}

export interface TransitionSpec {
  type: string;
  /** Seconds, 0–10. */
  duration: number;
}

export interface Control {
  id: string;
  label: string;
  help?: string;
  type: "number" | "boolean" | "choice" | "color" | "gradient" | "text" | "image";
  /** Numbers: 0–1 of the way from each target's min to its max. Others: the value itself. */
  targets: { path: string; min?: number; max?: number }[];
  /** Where the control stands when the scene is as written (worked out from the first target). */
  default: ParamValue;
}

export interface Asset {
  id: string;
  name: string;
  mime: "image/webp" | "image/png" | "image/jpeg";
  /** Base64. */
  data: string;
}

/** The node editor's picture: values from nodes, computed once per frame. */
export interface Graph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}
export interface GraphNode {
  id: string;
  type: string;
  /** Where the editor shows it. */
  x: number;
  y: number;
  params: ParamValues;
}
export interface GraphEdge {
  /** "<node>.<output>" */
  from: string;
  /** "<node>.<input>" */
  to: string;
}

// ---------------------------------------------------------------------------------------------------------------------

export interface TimelineDocument {
  format: typeof TIMELINE_FORMAT;
  version: typeof TIMELINE_VERSION;
  meta: { name: string; description: string; author: string; license: string };
  /** Which recording it belongs to: another version of the song has other times. */
  recording: { title: string; artist: string; duration: number; isrc?: string; mbid?: string };
  markers: Marker[];
  tracks: TimelineTrack[];
}
export interface Marker {
  id: string;
  /** Seconds. */
  time: number;
  end?: number;
  kind: string;
  label: string;
  basis: "person" | "estimated";
}
export interface TimelineTrack {
  id: string;
  /** "preset", "palette", "transition", or a mapping target. */
  target: string;
  enabled: boolean;
  keys: TimelineKey[];
}
export interface TimelineKey {
  time: number;
  value: number | string;
  /** How it gets there from the key before: "linear", "hold" or a curve. */
  ease: string;
}

/** Something normalize.ts changed or left out. */
export interface Note {
  path: string;
  code: string;
  message: string;
}

export type { Basis };
