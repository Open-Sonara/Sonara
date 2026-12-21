/**
 * Importing a preset of the MilkDrop family, whichever file it comes in: one `milkdrop` layer that holds the text, a few
 * controls, and an honest list of what won't look as it did. formats/milkdrop.ts and formats/butterchurn.ts use it.
 */
import { byteLength, LIMITS } from "../../scene/limits";
import { normalize } from "../../scene/normalize";
import { cleanText } from "../../scene/schema";
import { PRESET_FORMAT, PRESET_VERSION, type Note, type PresetDocument } from "../../scene/types";
import { parseEquations } from "./eel";
import { compactMilk, MAX_FILE_BYTES, readMilk } from "./file";
import { parseScript } from "./js";
import { compactConverted, readConverted } from "./json";
import { type Code, lineOf, type MilkPreset } from "./preset";
import { isFile } from "./shader/known";
import { ShaderTextError } from "./shader/tokens";
import { translateShader } from "./shader/translate";
import { MilkError } from "./tree";

export interface MilkImport {
  /** Through `normalize`. Null when the text can't become a preset. */
  preset: PresetDocument | null;
  /** What can't be run, with the line of the file (0 when the file has no lines to speak of). */
  problems: { line: number; message: string }[];
  /** What differs from what the author saw, and what to know before sharing it. */
  notes: string[];
  /** "partly": it runs, but parts are left out or stand in for something. */
  compatibility: "full" | "partly" | "none";
  /** The parts that are left out, and why. */
  missing: { part: string; reason: string }[];
  /** What normalize had to change. */
  changes: Note[];
}

export interface MilkCredits {
  /** "Author - Title.milk", as the packs name them: both are taken from it when nothing else is given. */
  fileName?: string;
  name?: string;
  author?: string;
  license?: string;
}

/** The layer's id in imported presets. */
export const LAYER_ID = "milk";
export const UNSEEN = "How much it flashes and moves is set to the highest until somebody has looked at it.";
const LICENSE = "The file doesn’t say under which license it may be shared.";

const failed = (message: string, line = 0): MilkImport => ({ preset: null, problems: [{ line, message }], notes: [], compatibility: "none", missing: [], changes: [] });

function creditsOf(credits: MilkCredits): { name: string; author: string } {
  const file = (credits.fileName ?? "").replace(/^.*[\\/]/, "").replace(/\.(milk|json)$/i, "");
  const split = file.indexOf(" - ");
  const name = credits.name?.trim() || (split > 0 ? file.slice(split + 3) : file).trim() || "Imported preset";
  const author = credits.author?.trim() || (split > 0 ? file.slice(0, split).trim() : "");
  return { name: cleanText(name, 100), author: cleanText(author, 100) };
}

/** Where a key of a .milk file is, counted from 1; 0 when it isn't there. */
function lineOfKey(text: string, key: string): number {
  const found = new RegExp(`^[\\s\\ufeff]*${key}\\s*=`, "im").exec(text);
  return found ? text.slice(0, found.index).split(/\r\n|\r|\n/).length : 0;
}

interface Part {
  /** In words, for people. */
  name: string;
  /** The keys' start in a .milk file: per_frame_ … */
  key: string;
  code: Code;
}

function partsOf(preset: MilkPreset): Part[] {
  const parts: Part[] = [
    { name: "the equations at the start", key: "per_frame_init_", code: preset.init },
    { name: "the equations of each frame", key: "per_frame_", code: preset.frame },
    { name: "the equations of the mesh", key: "per_pixel_", code: preset.pixel },
  ];
  for (const w of preset.waves) {
    const n = w.index;
    parts.push({ name: `wave ${n + 1}, at the start`, key: `wave_${n}_init`, code: w.init });
    parts.push({ name: `wave ${n + 1}, each frame`, key: `wave_${n}_per_frame`, code: w.frame });
    parts.push({ name: `wave ${n + 1}, each point`, key: `wave_${n}_per_point`, code: w.point });
  }
  for (const s of preset.shapes) {
    const n = s.index;
    parts.push({ name: `shape ${n + 1}, at the start`, key: `shape_${n}_init`, code: s.init });
    parts.push({ name: `shape ${n + 1}, each frame`, key: `shape_${n}_per_frame`, code: s.frame });
  }
  return parts;
}

/** Nothing in the file proves that it's calm: what it does depends on the music and on its equations. */
const accessibility = { flashing: "strong", motion: "high" } as const;

export function importMilkFamily(text: string, kind: "milk" | "json", credits: MilkCredits = {}): MilkImport {
  if (byteLength(text) > MAX_FILE_BYTES) return failed(`The file is larger than ${MAX_FILE_BYTES / 1024} KB.`);
  const json = kind === "json";
  if (json !== /^\s*\{/.test(text)) return failed(json ? "This isn’t a preset converted for Butterchurn (JSON)." : "This isn’t a MilkDrop preset.");
  const read = json ? readConverted(text) : readMilk(text);
  if (!read.preset) return failed(read.error);
  const { preset } = read;

  const notes: string[] = [];
  // As a preset keeps code (scene/schema.ts): line ends of one kind, no control characters.
  let code = text.replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "");
  if (byteLength(code) > LIMITS.code_bytes) {
    code = json ? compactConverted(text) : compactMilk(text);
    if (byteLength(code) > LIMITS.code_bytes) return failed(`Even without comments and spaces it’s longer than ${LIMITS.code_bytes / 1024} KB, the most a preset can hold.`);
    notes.push("It was shortened to fit (comments, spaces and parts that are switched off are left out). The original file is kept and exported.");
  }

  const problems: MilkImport["problems"] = [];
  const missing: MilkImport["missing"] = [];
  for (const part of partsOf(preset)) {
    if (!part.code.text.trim()) continue;
    try {
      if (part.code.dialect === "js") parseScript(part.code.text);
      else parseEquations(part.code.text);
    } catch (error) {
      if (!(error instanceof MilkError)) throw error;
      const n = lineOf(part.code, error.at);
      const key = part.key === "per_pixel_" && lineOfKey(text, "per_vertex_1") ? "per_vertex_" : part.key;
      problems.push({ line: json ? 0 : lineOfKey(text, `${key}${n}`), message: json ? `${part.name}: ${error.message}.` : `${key}${n}: ${error.message}.` });
      missing.push({ part: part.name, reason: `${error.message}.` });
    }
  }

  const files = new Set<string>();
  for (const shader of ["warp", "comp"] as const) {
    if (!preset[shader].trim()) continue;
    const name = shader === "warp" ? "the warp shader" : "the composite shader";
    try {
      for (const file of translateShader(preset[shader], { dialect: preset.language, kind: shader }).files) if (isFile(file)) files.add(file);
    } catch (error) {
      if (!(error instanceof ShaderTextError)) throw error;
      problems.push({ line: json ? 0 : lineOfKey(text, `${shader}_${error.line}`), message: json ? `${name}, line ${error.line}: ${error.message}.` : `${shader}_${error.line}: ${error.message}.` });
      missing.push({ part: name, reason: `${error.message}. The preset is drawn without it.` });
    }
  }
  if (files.size) notes.push(`It shows pictures that aren’t part of the file (${[...files].sort().join(", ")}). The cover stands in for them until you choose pictures.`);
  notes.push(UNSEEN);
  if (!credits.license) notes.push(LICENSE);

  const { name, author } = creditsOf(credits);
  const pictures = [...files].sort().slice(0, 4);
  const path = `layers.${LAYER_ID}.params`;
  const { doc, notes: changes } = normalize({
    format: PRESET_FORMAT,
    version: PRESET_VERSION,
    meta: {
      name,
      author,
      license: credits.license ?? "",
      description: json ? "Imported from a MilkDrop preset converted for Butterchurn." : `Imported from a MilkDrop ${preset.version >= 200 ? "2" : "1"} preset.`,
      version: "1.0.0",
      category: "abstract",
      tags: json ? ["milkdrop", "butterchurn"] : ["milkdrop"],
    },
    accessibility,
    scene: { background: { color: "#000000" }, layers: [{ id: LAYER_ID, type: "milkdrop", params: { preset: code } }], effects: [], mappings: [], palette: {} },
    controls: [
      { id: "speed", label: "Speed", targets: [{ path: `${path}.speed`, min: 0.25, max: 1.75 }] },
      { id: "reaction", label: "Reaction to the music", targets: [{ path: `${path}.reaction`, min: 0, max: 2 }] },
      { id: "brightness", label: "Brightness", targets: [{ path: `${path}.brightness`, min: 0.25, max: 1.75 }] },
      { id: "tint", label: "Colors of the palette", targets: [{ path: `${path}.tint`, min: 0, max: 1 }] },
      ...pictures.map((file, i) => ({ id: `picture-${i + 1}`, label: `Picture for “${file}”`, targets: [{ path: `${path}.picture_${i + 1}` }] })),
    ],
  });
  if (!doc) return { ...failed("The preset couldn’t be made from it."), changes };
  return { preset: doc, problems, notes, compatibility: missing.length || files.size ? "partly" : "full", missing, changes };
}

/** The text of the first MilkDrop layer that holds this kind of file. */
export function milkTextOf(preset: PresetDocument, kind: "milk" | "json"): string | null {
  for (const layer of preset.scene.layers) {
    const text = layer.params.preset;
    if (layer.type === "milkdrop" && typeof text === "string" && /^\s*\{/.test(text) === (kind === "json")) return text;
  }
  return null;
}
