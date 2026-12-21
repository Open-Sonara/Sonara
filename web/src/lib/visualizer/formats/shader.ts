/**
 * What importing shaders from elsewhere has in common: a preset with one shader layer that holds the text as it came,
 * a control for each value it asks for, and what the text says about its author and license.
 */
import { startValues, type DeclaredParam } from "../layers/shader/declare";
import type { ShaderPlan } from "../layers/shader/plan";
import { normalize } from "../scene/normalize";
import { cleanText } from "../scene/schema";
import { PRESET_FORMAT, PRESET_VERSION, type Note, type PresetDocument } from "../scene/types";

/** What somebody can say about a shader that its text doesn't. */
export interface ShaderCredits {
  name?: string;
  author?: string;
  license?: string;
  /** Where it's from. Only kept, never opened. */
  homepage?: string;
}

export interface ShaderImport {
  /** Through `normalize`. Null when the text isn't a shader of this kind at all. */
  preset: PresetDocument | null;
  /** Why it can't be drawn as it is, by line. The preset is there anyway, for the editor. */
  problems: { line: number; message: string }[];
  /** What differs from what the author saw, and what to know about the license. */
  notes: string[];
  /** "partly": it runs, but something is missing or replaced. */
  compatibility: "full" | "partly" | "none";
  /** What normalize had to change. */
  changes: Note[];
}

/** Lines of comments at the start of a text, without their signs. */
function comments(code: string): string[] {
  const found = code.slice(0, 6000).match(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g) ?? [];
  return found.flatMap((c) => c.replace(/^\/\*+|\*+\/$|^\/\/+/g, "").split("\n")).map((l) => l.replace(/^[\s*/#=-]+/, "").trim());
}

const LICENSES: [RegExp, string][] = [
  [/\bCC0\b|creative commons zero|public domain/i, "CC0-1.0"],
  [/\bCC[ -]BY[ -]NC[ -]SA\b|NonCommercial[ -]ShareAlike/i, "CC-BY-NC-SA-3.0"],
  [/\bCC[ -]BY[ -]NC[ -]ND\b/i, "CC-BY-NC-ND-3.0"],
  [/\bCC[ -]BY[ -]NC\b/i, "CC-BY-NC-3.0"],
  [/\bCC[ -]BY[ -]SA\b|Attribution[ -]ShareAlike/i, "CC-BY-SA-3.0"],
  [/\bCC[ -]BY\b/i, "CC-BY-3.0"],
  [/\bMIT licen[sc]e|licen[sc]e:?\s*MIT\b|Permission is hereby granted, free of charge/i, "MIT"],
  [/\bApache(?: License)?,? (?:Version )?2/i, "Apache-2.0"],
  [/\bBSD\b/i, "BSD-3-Clause"],
  [/\bGPL(?:v|-| version )?3/i, "GPL-3.0-or-later"],
];

/** Author and license as the comments say them. Empty when they don't. */
export function creditsOf(code: string): { author: string; license: string } {
  const lines = comments(code);
  let author = "";
  for (const line of lines) {
    const [, who] = /^(?:(?:created|written|made|coded|shader)\s+by|author\s*:?|(?:copyright\s*)?(?:©|\(c\))\s*(?:\d{4}\s*(?:-\s*\d{4})?,?)?|copyright\s+\d{4}\s+(?:by\s+)?)\s*(.{2,})$/i.exec(line) ?? [];
    if (!who) continue;
    author = cleanText(who.split(/\s+-\s+|\s+https?:|,\s*\d{4}|\/\d{4}|\.\s|\(/)[0].trim(), 100);
    break;
  }
  const text = lines.join("\n");
  const version = /(?:CC[ -]BY[\w -]*?|Creative Commons[\w -]*?|International\s*)\s(4\.0)/i.test(text) ? "4.0" : "3.0";
  const license = LICENSES.find(([pattern]) => pattern.test(text))?.[1] ?? "";
  return { author, license: license.startsWith("CC-BY") ? license.replace("3.0", version) : license };
}

const CONTROL_KINDS = new Set(["color", "gradient", "image"]);

/** Controls for the values a shader asks for, the first twelve. */
function controlsOf(params: readonly DeclaredParam[], path: string) {
  return params
    .filter((p) => p.type !== "event")
    .flatMap((p) => p.slots.map((slot, i) => ({ id: p.slots.length > 1 ? `${p.name}-${"xy"[i]}` : p.name, label: p.slots.length > 1 ? `${p.label}, ${i ? "up and down" : "sideways"}` : p.label, targets: [CONTROL_KINDS.has(p.type) ? { path: `${path}.${slot}` } : { path: `${path}.${slot}`, min: 0, max: 1 }] })))
    .slice(0, 12);
}

export function presetOf(code: string, plan: ShaderPlan, credits: Required<ShaderCredits>, description: string, tags: string[]): { doc: PresetDocument | null; notes: Note[] } {
  const { doc, notes } = normalize({
    format: PRESET_FORMAT,
    version: PRESET_VERSION,
    meta: { name: credits.name, author: credits.author, license: credits.license, ...(credits.homepage ? { homepage: credits.homepage } : {}), description, version: "1.0.0", category: "shader", tags },
    // Nobody has looked at it yet: the careful answer until somebody does.
    accessibility: { flashing: "strong", motion: "high" },
    scene: { background: { color: "#000000" }, layers: [{ id: "shader", type: "shader", params: { code, ...startValues(plan.params) } }], effects: [], mappings: [], palette: {} },
    controls: controlsOf(plan.params, "layers.shader.params"),
  });
  return { doc: doc ?? null, notes };
}

export const UNSEEN = "How much it flashes and moves is set to the highest until somebody has looked at it.";

/** The text of the first shader layer that is of this kind. */
export function codeOf(preset: PresetDocument, fits: (code: string) => boolean): string | null {
  for (const layer of preset.scene.layers) {
    const { code } = layer.params;
    if (layer.type === "shader" && typeof code === "string" && fits(code)) return code;
  }
  return null;
}
