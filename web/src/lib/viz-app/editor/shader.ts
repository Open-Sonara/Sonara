/**
 * Sonara Visualizer (Phase 44), editor: what the code editor knows about code layers: which kind of code a text is, what
 * a shader can read (the engine's frame block, `render/gl/glsl.ts`, and the layer's own parameters), and when imported
 * code waits for "Run". Text in, data out: nothing here compiles or runs code.
 * Not desktop-synced; no `next/*` imports.
 */
import { startValues } from "@/lib/visualizer/layers/shader/declare";
import { dialectOf as shaderDialect, planShader, type ShaderPlan } from "@/lib/visualizer/layers/shader/plan";
import { FRAME_BLOCK } from "@/lib/visualizer/render/gl/glsl";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import type { Lookup } from "@/lib/visualizer/scene/live";
import type { CodeParam, ParamValues } from "@/lib/visualizer/scene/schema";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { removeLayer } from "./edit";

export type Dialect = "sonara" | "shadertoy" | "isf" | "milk";

export const DIALECT_WORDS: Record<Dialect, string> = {
  sonara: "Sonara shader",
  shadertoy: "Shadertoy shader",
  isf: "ISF shader",
  milk: "MilkDrop preset",
};

/** Which kind of code a text is, as the engine reads it (ISF starts with a JSON comment; Shadertoy has `mainImage`). */
export function dialectOf(code: string, language: CodeParam["language"] = "glsl"): Dialect {
  return language === "milk" ? "milk" : shaderDialect(code);
}

/** What the engine makes of shader text before anything is compiled: declared values, problems by line, notes. */
export function planOf(code: string): ShaderPlan {
  return planShader(code);
}

/**
 * Values the text declares now that it didn't declare before start where the text says (`= 1.5`); the others keep
 * what the person set.
 */
export function newlyDeclared(before: ShaderPlan | null, after: ShaderPlan): ParamValues {
  const known = new Set((before?.params ?? []).map((p) => `${p.name}:${p.type}:${p.slots.join(",")}`));
  return startValues(after.params.filter((p) => !known.has(`${p.name}:${p.type}:${p.slots.join(",")}`)));
}

/** What the person should know about a dialect, one sentence. */
export function dialectNote(dialect: Dialect): string {
  switch (dialect) {
    case "sonara":
      return "Write vec4 draw(vec2 uv): uv runs from 0 to 1 from the bottom left; return the color premultiplied. A line like uniform float twist; // \"Twist\" 0..4 = 1 gives it a value of its own.";
    case "shadertoy":
      return "Recognised as a Shadertoy shader: mainImage gets the usual inputs (iTime, iResolution, iChannel0 …).";
    case "isf":
      return "Recognised as an ISF shader: its inputs become values of this layer.";
    case "milk":
      return "Equations and shaders of a MilkDrop preset, read by Sonara's own reader.";
  }
}

export interface ReferenceItem {
  name: string;
  text: string;
}
export interface ReferenceGroup {
  title: string;
  items: ReferenceItem[];
}

/** Meanings of the frame block's names; a name the engine adds later still shows, without words. */
const MEANINGS: Record<string, string> = {
  uTime: "Seconds of the picture (stands still when paused)",
  uDelta: "Seconds since the last frame",
  uPosition: "Where the song is, in seconds",
  uDuration: "How long the song is, in seconds",
  uBass: "Bass, 0–1",
  uMid: "Middle, 0–1",
  uTreble: "Treble, 0–1",
  uEnergy: "How full the sound is, 0–1",
  uBeat: "1 on a beat, falling to 0",
  uBeatPhase: "0–1 from one beat to the next",
  uOnset: "1 when a sound starts, falling to 0",
  uFlux: "How much the spectrum rises, 0–1",
  uCentroid: "How bright the sound is, 0–1",
  uBalance: "Left (−1) to right (1)",
  uWidth: "How wide the stereo is, 0–1",
  uLoudness: "Loudness, 0–1",
  uPlaying: "1 while the music plays",
  uBpm: "Beats per minute, estimated",
  uPeak: "The loudest moment just now, 0–1",
  uSeed: "A number of this preset, for variety",
  uMotion: "1, or less with reduced motion",
  uDetail: "Detail of the quality setting, 0–1",
  uIntensity: "The person's intensity setting, 0–1",
  uPixelRatio: "Device pixels per CSS pixel",
  uPaletteCount: "How many palette colors there are",
  uPaletteTurn: "How far the palette has turned",
  uArtworkAspect: "Width / height of the cover",
  uHasArtwork: "1 when there is a cover",
  uFrame: "Frames drawn so far",
  uResolution: "The size of the picture in pixels",
  uPhase: "Seconds that run with this layer's speed",
};

const HELPERS: ReferenceItem[] = [
  { name: "centered(uv)", text: "Coordinates around the middle, y −1 to 1, circles stay round" },
  { name: "spectrum(x)", text: "How loud a frequency is, x from 0 (low) to 1 (high)" },
  { name: "spectrumPeak(x)", text: "The same, falling slowly" },
  { name: "wave(x)", text: "The sound's shape, −1 to 1" },
  { name: "palette(t)", text: "The palette as a ring" },
  { name: "ramp(t)", text: "From the first palette color to the last" },
  { name: "artwork(uv)", text: "The cover; transparent without one" },
  { name: "noise(p)", text: "Smooth noise, 0–1" },
  { name: "fbm(p)", text: "Four octaves of noise" },
  { name: "hash(p)", text: "A random number for a point" },
  { name: "premul(color, alpha)", text: "Color and opacity as draw() returns them" },
  { name: "over(a, b)", text: "a over b" },
  { name: "edge(d)", text: "1 inside, 0 outside, one pixel soft" },
  { name: "pick(gradient, t)", text: "A gradient value of this layer at t" },
  { name: "picture(image, uv)", text: "An image value of this layer" },
  { name: "grain()", text: "Even grain against bands, −0.5 to 0.5" },
  { name: "band(i)", text: "One of 32 bands, 0 (low) to 31 (high)" },
  { name: "decay(seconds)", text: "What is left after this frame of something that fades in so many seconds" },
];

/** What a shader of this layer type can read: what its code declares, the frame block, the layer's own values (u_<key>), helpers. */
export function referenceFor(layerType: string, plan: ShaderPlan | null = null, lookup: Lookup = CATALOG): ReferenceGroup[] {
  const names = [...FRAME_BLOCK.matchAll(/^#define\s+(u[A-Za-z]+)\s/gm)].map((m) => m[1]);
  const frame = [...names, "uResolution", "uPhase"].map((name) => ({ name, text: MEANINGS[name] ?? "" }));
  const declared = (plan?.params ?? []).map((p) => ({ name: p.name, text: p.label }));
  const sound = new Set(["uBass", "uMid", "uTreble", "uEnergy", "uBeat", "uBeatPhase", "uOnset", "uFlux", "uCentroid", "uBalance", "uWidth", "uLoudness", "uPeak", "uBpm", "uPlaying"]);
  const time = new Set(["uTime", "uDelta", "uPosition", "uDuration", "uFrame", "uPhase"]);
  const own = (lookup.layer(layerType)?.spec.params ?? [])
    .filter((p) => p.type !== "code")
    .map((p) => ({ name: `u_${p.key}`, text: p.label }));
  return [
    { title: "Declared by the code", items: declared },
    { title: "Sound", items: frame.filter((i) => sound.has(i.name)) },
    { title: "Time", items: frame.filter((i) => time.has(i.name)) },
    { title: "Values of this layer", items: own },
    { title: "Picture and settings", items: frame.filter((i) => !sound.has(i.name) && !time.has(i.name)) },
    { title: "Helpers", items: HELPERS },
  ].filter((g) => g.items.length > 0);
}

/** Layers with code (shader text, MilkDrop equations). */
export function codeLayers(doc: PresetDocument, lookup: Lookup = CATALOG): string[] {
  return doc.scene.layers.filter((l) => lookup.layer(l.type)?.spec.params.some((p) => p.type === "code")).map((l) => l.id);
}

/**
 * Code that came from somewhere else runs only after the person says "Run": the preset was imported, made from a file
 * or a module, or isn't theirs and isn't Sonara's own.
 */
export function codeWaits(doc: PresetDocument, info: { origin?: string | null; source_format?: string | null; mine: boolean; builtin: boolean }, lookup: Lookup = CATALOG): boolean {
  if (info.builtin || codeLayers(doc, lookup).length === 0) return false;
  const from = info.origin ?? "";
  return from === "import" || from === "template" || from === "module" || Boolean(info.source_format) || !info.mine;
}

/** The document without its code layers, for a preview that waits for "Run". */
export function withoutCode(doc: PresetDocument, lookup: Lookup = CATALOG): PresetDocument {
  let out = doc;
  for (const id of codeLayers(doc, lookup)) out = removeLayer(out, id);
  if (out.fallback) out = { ...out, fallback: { ...out.fallback, layers: out.fallback.layers.filter((l) => !lookup.layer(l.type)?.spec.params.some((p) => p.type === "code")) } };
  return out;
}

/** Lines and columns for a caret position. */
export function lineAt(text: string, offset: number): number {
  let line = 1;
  for (let i = 0; i < offset && i < text.length; i++) if (text.charCodeAt(i) === 10) line++;
  return line;
}

/** The offset where a line starts (1-based), for "go to line". */
export function offsetOfLine(text: string, line: number): number {
  let at = 0;
  for (let l = 1; l < line; l++) {
    const next = text.indexOf("\n", at);
    if (next < 0) return text.length;
    at = next + 1;
  }
  return at;
}

/** Tab and Shift+Tab over the selected lines: two spaces in, or out. */
export function indent(text: string, start: number, end: number, out: boolean): { text: string; start: number; end: number } {
  const from = text.lastIndexOf("\n", start - 1) + 1;
  if (!out && start === end) {
    return { text: `${text.slice(0, start)}  ${text.slice(end)}`, start: start + 2, end: start + 2 };
  }
  const to = end > from && text[end - 1] === "\n" ? end - 1 : end;
  const lines = text.slice(from, to).split("\n");
  let first = 0;
  let total = 0;
  const changed = lines.map((line, i) => {
    if (!out) {
      if (i === 0) first = 2;
      total += 2;
      return `  ${line}`;
    }
    const cut = line.startsWith("  ") ? 2 : line.startsWith(" ") || line.startsWith("\t") ? 1 : 0;
    if (i === 0) first = -cut;
    total -= cut;
    return line.slice(cut);
  });
  const next = `${text.slice(0, from)}${changed.join("\n")}${text.slice(to)}`;
  return { text: next, start: Math.max(from, start + first), end: Math.max(from, end + total) };
}
