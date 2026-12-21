/**
 * Reads presets that were converted for browsers (Butterchurn's JSON): the same preset with other names, its equations
 * as JavaScript (read by js.ts, never run) or as MilkDrop's own text, its shaders as GLSL.
 */
import { MAX_FILE_BYTES } from "./file";
import { type Code, type MilkPreset, NO_CODE, type ReadResult } from "./preset";
import { PRESET_VALUES, SHAPE_VALUES, type Values, type ValueSpec, valuesFrom, WAVE_VALUES } from "./values";

type Json = Record<string, unknown>;
const isObject = (x: unknown): x is Json => typeof x === "object" && x !== null && !Array.isArray(x);
const textOf = (x: unknown): string => (typeof x === "string" ? x : "");
/** Its successors have more than four of each. */
const MOST_PARTS = 16;

function valuesOf(specs: readonly ValueSpec[], from: unknown): Values {
  const source = isObject(from) ? from : {};
  return valuesFrom(specs, (spec) => {
    const raw = source[spec.json ?? spec.name];
    return typeof raw === "number" ? raw : typeof raw === "boolean" ? Number(raw) : undefined;
  });
}

/** `frame` → `frame_eqs_eel`, or `frame_eqs_str` when that isn't there. */
function codeOf(from: Json, name: string): Code {
  const own = textOf(from[`${name}_eqs_eel`]);
  if (own.trim()) return { text: own.replace(/\/\/[^\n]*/g, ""), dialect: "eel", lines: [] };
  const text = textOf(from[`${name}_eqs_str`]);
  return text.trim() ? { text, dialect: "js", lines: [] } : NO_CODE;
}

export function parseJson(text: string): Json | null {
  if (text.length > MAX_FILE_BYTES) return null;
  try {
    const parsed: unknown = JSON.parse(text);
    return isObject(parsed) && isObject(parsed.baseVals) ? parsed : null;
  } catch {
    return null;
  }
}

export function readConverted(text: string): ReadResult {
  if (text.length > MAX_FILE_BYTES) return { error: `The file is larger than ${MAX_FILE_BYTES / 1024} KB.` };
  const json = parseJson(text);
  if (!json) return { error: "This isn’t a converted MilkDrop preset." };
  const base = json.baseVals as Json;
  const values = valuesOf(PRESET_VALUES, base);
  // Its players show motion vectors unless a preset says no.
  if (base.mv_a === undefined) values.mv_a = base.bmotionvectorson === 0 ? 0 : 1;
  const parts = (x: unknown) => (Array.isArray(x) ? x.slice(0, MOST_PARTS).map((part) => (isObject(part) ? part : {})) : []);
  const preset: MilkPreset = {
    format: "json",
    version: 200,
    values,
    init: codeOf(json, "init"),
    frame: codeOf(json, "frame"),
    pixel: codeOf(json, "pixel"),
    waves: [],
    shapes: [],
    warp: textOf(json.warp),
    comp: textOf(json.comp),
    language: "glsl",
  };
  parts(json.waves).forEach((part, index) => {
    const own = valuesOf(WAVE_VALUES, part.baseVals);
    if (own.enabled) preset.waves.push({ index, values: own, init: codeOf(part, "init"), frame: codeOf(part, "frame"), point: codeOf(part, "point") });
  });
  parts(json.shapes).forEach((part, index) => {
    const own = valuesOf(SHAPE_VALUES, part.baseVals);
    if (own.enabled) preset.shapes.push({ index, values: own, init: codeOf(part, "init"), frame: codeOf(part, "frame") });
  });
  return { preset };
}

/** The same preset without spaces, unknown keys and the parts that are switched off. */
export function compactConverted(text: string): string {
  const json = parseJson(text);
  if (!json) return text;
  const pick = (from: Json, names: string[]) => Object.fromEntries(names.filter((n) => from[n] !== undefined && from[n] !== "").map((n) => [n, from[n]]));
  const code = (names: string[]) => names.flatMap((n) => [`${n}_eqs_eel`, `${n}_eqs_str`]);
  const list = (x: unknown, names: string[]) => (Array.isArray(x) ? x.map((p) => (isObject(p) && isObject(p.baseVals) && p.baseVals.enabled ? { baseVals: p.baseVals, ...pick(p, code(names)) } : {})) : undefined);
  return JSON.stringify({ baseVals: json.baseVals, ...pick(json, [...code(["init", "frame", "pixel"]), "warp", "comp"]), shapes: list(json.shapes, ["init", "frame"]), waves: list(json.waves, ["init", "frame", "point"]) });
}
