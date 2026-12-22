/** What the three ways of drawing have in common. The stage works with this and doesn't care which one it has. */
import type { AnalysisFrame } from "../analysis/frame";
import type { Backend } from "../scene/types";
import type { GlContext } from "./gl/context";
import type { QualitySettings } from "./quality";
import type { RunLayer, SceneRun, Surface } from "./run";
import type { SafetySettings } from "./safety-settings";
import type { StageMedia, TransitionModule } from "./types";

export interface FrameInput {
  frame: AnalysisFrame;
  /** Real seconds since the last drawn frame. */
  dt: number;
  media: StageMedia;
  quality: QualitySettings;
  safety: SafetySettings;
  /** No background color and no layers of the group "background": what lies under the canvas shows through. */
  transparent: boolean;
  /** Groups or types of layers that aren't drawn (saved pictures). */
  without?: readonly string[];
}

/** What to draw: one preset, or two on the way from one to the other. */
export interface Drawing {
  current: SceneRun;
  next: SceneRun | null;
  /** `live`: both move; otherwise the old picture stands still, so only one preset costs anything. */
  transition: { module: TransitionModule; progress: number; live: boolean } | null;
}

export interface Compositor {
  readonly backend: Backend;
  readonly canvas: HTMLElement;
  readonly gl: GlContext | null;
  readonly gpuMs: number | null;
  /** Pixels of the picture. */
  resize(width: number, height: number): void;
  /** The next picture has nothing to do with the last one: the flash limiter starts anew. */
  reset(): void;
  /** Gets a transition ready; `draw` cuts when it wasn't. */
  prepare(module: TransitionModule): Promise<void>;
  draw(drawing: Drawing, input: FrameInput): void;
  /** One picture in any size as RGBA rows from the top, or null where there are no pixels (lite). */
  read(drawing: Drawing, input: FrameInput, width: number, height: number): Uint8ClampedArray<ArrayBuffer> | null;
  dispose(): void;
}

/** Whether a layer is drawn now: not when it's hidden or left out, and no backdrops in a transparent picture. */
export function visible(run: SceneRun, layer: RunLayer, input: FrameInput): boolean {
  const { group, type } = layer.live.entry.spec;
  const { without } = input;
  return run.shown(layer) && !(input.transparent && group === "background") && !(without && (without.includes(group) || without.includes(type)));
}

export function newSurface(): Surface | null {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  return ctx ? { canvas, ctx, texture: null, drawn: false } : null;
}

/** True when the size changed (the canvas is empty then). */
export function sizeSurface(surface: Surface, width: number, height: number): boolean {
  const { canvas } = surface;
  if (canvas.width === width && canvas.height === height) return false;
  canvas.width = width;
  canvas.height = height;
  return true;
}
