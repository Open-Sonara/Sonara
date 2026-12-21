/** A preset of the MilkDrop family after reading, whichever file it came from. The layer (layers/milkdrop) runs it. */
import type { Values } from "./values";

/** Equations as text, with where each of the file's lines starts in it. */
export interface Code {
  text: string;
  dialect: "eel" | "js";
  /** Position in `text` → number of the line in the file's list. */
  lines: { at: number; line: number }[];
}

export interface WaveSource {
  index: number;
  values: Values;
  init: Code;
  frame: Code;
  point: Code;
}
export interface ShapeSource {
  index: number;
  values: Values;
  init: Code;
  frame: Code;
}

export interface MilkPreset {
  /** "json": the packs converted for browsers. */
  format: "milk" | "json";
  /** What the file says about itself: 100, 200, 201. */
  version: number;
  values: Values;
  init: Code;
  frame: Code;
  pixel: Code;
  /** Only the ones that are switched on. */
  waves: WaveSource[];
  shapes: ShapeSource[];
  /** Shader text, "" = none. */
  warp: string;
  comp: string;
  language: "hlsl" | "glsl";
}

export type ReadResult = { preset: MilkPreset; error?: undefined } | { preset?: undefined; error: string };

export const NO_CODE: Code = { text: "", dialect: "eel", lines: [] };

/** The file's line that a position in the joined text comes from. */
export function lineOf(code: Code, at: number): number {
  let line = 1;
  for (const l of code.lines) {
    if (l.at > at) break;
    line = l.line;
  }
  return line;
}
