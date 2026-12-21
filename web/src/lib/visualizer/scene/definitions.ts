/** How layers, effects, transitions and presets introduce themselves. Types only. */
import type { AnalysisNeeds } from "../analysis/sources/types";
import type { EffectModule, LayerModule, TransitionModule } from "../render/types";
import type { ParamList, ParamValues } from "./schema";
import type { Backend, Flashing, Motion } from "./types";

export type LayerGroup = "background" | "spectrum" | "waveform" | "particles" | "geometry" | "shader" | "3d" | "artwork" | "text" | "video" | "other";

/** The part of a layer that is data (goes into the catalog). */
export interface LayerSpec<P extends ParamList = ParamList> {
  type: string;
  label: string;
  help: string;
  group: LayerGroup;
  backends: readonly Backend[];
  /** With default parameters and no mappings. */
  flashing: Flashing;
  motion: Motion;
  /** Rough GPU and CPU cost at 1080p with default parameters; a scene of 100 is what "Balanced" is made for. */
  cost: number;
  /** 0–1: how much of the picture it usually covers (weighs opacity in the flashing floor). */
  coverage: number;
  params: P;
  /** Parameters that need a new instance when edited (code, what is loaded). Others are read every frame. */
  rebuild?: readonly string[];
  /** Ready-made connections an editor offers as switches ("Bass → size"); see links.ts. */
  links?: readonly LayerLink[];
  /** False: too heavy where WebGL is drawn by the processor; a preset's fallback scene is drawn there, if it has one. */
  software?: boolean;
}

/** One switch: ordinary connections from the music to parameters of this layer. */
export interface LayerLink {
  id: string;
  label: string;
  mappings: readonly LinkMapping[];
}

export interface LinkMapping {
  source: string;
  /** A parameter of the layer. */
  param: string;
  min: number;
  max: number;
  mode?: "set" | "add" | "multiply";
  attack?: number;
  release?: number;
  curve?: string;
  threshold?: number;
}

export interface LayerEntry {
  spec: LayerSpec;
  /** What it reads from the analysis with these values. */
  needs(params: ParamValues): AnalysisNeeds;
  /** Split off: nothing of a layer's code loads before a preset uses it. */
  load(): Promise<LayerModule>;
}

export interface EffectSpec<P extends ParamList = ParamList> {
  type: string;
  label: string;
  help: string;
  backends: readonly Backend[];
  flashing: Flashing;
  motion: Motion;
  cost: number;
  params: P;
}

export interface EffectEntry {
  spec: EffectSpec;
  needs?(params: ParamValues): AnalysisNeeds;
  load(): Promise<EffectModule>;
}

export interface TransitionInfo {
  id: string;
  label: string;
  backends: readonly Backend[];
  flashing: Flashing;
  motion: Motion;
}

export interface TransitionEntry {
  spec: TransitionInfo;
  load(): Promise<TransitionModule>;
}
