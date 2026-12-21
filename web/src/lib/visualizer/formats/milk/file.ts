/**
 * Reads .milk files. They look like .ini files but aren't: the first of two equal keys counts, keys have no case, code
 * comes as numbered lines and ends at the first number that is missing, lines of equations continue each other without
 * a break, and lines of shaders are lines.
 */
import { type Code, type MilkPreset, NO_CODE, type ReadResult } from "./preset";
import { PRESET_VALUES, SHAPE_VALUES, type Values, valuesFrom, WAVE_VALUES } from "./values";

export const MAX_FILE_BYTES = 512 * 1024;
/** MilkDrop has four of each, its successors sixteen. */
const MOST_PARTS = 16;

type Entries = Map<string, string>;

function entriesOf(text: string): Entries {
  const out: Entries = new Map();
  for (const line of text.split(/\r\n|\r|\n/)) {
    const trimmed = line.replace(/^[\s\ufeff]+/, "");
    if (!trimmed || trimmed.startsWith("[")) continue;
    const end = trimmed.search(/[=\s]/);
    if (end <= 0) continue;
    const key = trimmed.slice(0, end).toLowerCase();
    if (!/^[a-z_][a-z0-9_]*$/.test(key) || out.has(key)) continue;
    // "key = value" also occurs.
    const rest = trimmed.slice(end);
    out.set(key, trimmed[end] === "=" ? rest.slice(1) : rest.replace(/^\s*=?/, ""));
  }
  return out;
}

/** What's in front of `//` (or `\\`, which old files use for the same). */
const withoutComment = (line: string): string => {
  const at = line.search(/\/\/|\\\\/);
  return at < 0 ? line : line.slice(0, at);
};

function linesOf(entries: Entries, prefix: string): { line: number; text: string }[] {
  const out: { line: number; text: string }[] = [];
  // Counting starts at 1; a few files start at 0.
  for (let n = entries.has(`${prefix}1`) || !entries.has(`${prefix}0`) ? 1 : 0; ; n += 1) {
    const text = entries.get(prefix + n);
    if (text === undefined) return out;
    out.push({ line: n, text: text.replace(/^\s*`/, "") });
  }
}

function equations(entries: Entries, ...prefixes: string[]): Code {
  for (const prefix of prefixes) {
    const lines = linesOf(entries, prefix);
    if (!lines.length) continue;
    const code: Code = { text: "", dialect: "eel", lines: [] };
    for (const { line, text } of lines) {
      const part = withoutComment(text);
      if (!part.trim()) continue;
      code.lines.push({ at: code.text.length, line });
      code.text += part;
    }
    return code;
  }
  return NO_CODE;
}

const shader = (entries: Entries, prefix: string): string =>
  linesOf(entries, prefix)
    .map((l) => l.text)
    .join("\n");

const numberOf = (text: string | undefined): number | undefined => {
  if (text === undefined) return undefined;
  const found = /^\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?/i.exec(text);
  return found ? Number(found[0]) : undefined;
};

/** Tells a .milk file from anything else: it has at least one key of the format. */
const KEYS = ["fdecay", "fgammaadj", "nwavemode", "zoom", "milkdrop_preset_version", "per_frame_init_1", "per_frame_1", "per_pixel_1", "per_vertex_1", "warp_1", "comp_1", "wavecode_0_enabled", "shapecode_0_enabled"];
const looksRight = (text: string, entries: Entries): boolean => /^[\s\ufeff]*\[preset\d*\]/i.test(text) || KEYS.some((key) => entries.has(key));

export function readMilk(text: string): ReadResult {
  if (text.length > MAX_FILE_BYTES) return { error: `The file is larger than ${MAX_FILE_BYTES / 1024} KB.` };
  const entries = entriesOf(text.replace(/\0/g, ""));
  if (!looksRight(text, entries)) return { error: "This isn’t a MilkDrop preset." };
  const read = (key: string) => numberOf(entries.get(key));

  const values = valuesFrom(PRESET_VALUES, (spec) => read(spec.file));
  if (!entries.has("mv_a")) values.mv_a = (read("bmotionvectorson") ?? 0) > 0 ? 1 : 0;

  const version = read("milkdrop_preset_version") ?? 100;
  const model = read("psversion");
  const uses = (key: string) => version >= 200 && (version >= 201 ? (read(key) ?? 2) : (model ?? 2)) > 0;
  const preset: MilkPreset = {
    format: "milk",
    version,
    values,
    init: equations(entries, "per_frame_init_"),
    frame: equations(entries, "per_frame_"),
    pixel: equations(entries, "per_pixel_", "per_vertex_"),
    waves: [],
    shapes: [],
    warp: uses("psversion_warp") ? shader(entries, "warp_") : "",
    comp: uses("psversion_comp") ? shader(entries, "comp_") : "",
    language: "hlsl",
  };
  for (let i = 0; i < MOST_PARTS; i += 1) {
    const wave: Values = valuesFrom(WAVE_VALUES, (spec) => read(`wavecode_${i}_${spec.file}`));
    if (wave.enabled)
      preset.waves.push({
        index: i,
        values: wave,
        init: equations(entries, `wave_${i}_init`),
        frame: equations(entries, `wave_${i}_per_frame`),
        point: equations(entries, `wave_${i}_per_point`),
      });
    const shape: Values = valuesFrom(SHAPE_VALUES, (spec) => read(`shapecode_${i}_${spec.file}`));
    if (shape.enabled) preset.shapes.push({ index: i, values: shape, init: equations(entries, `shape_${i}_init`), frame: equations(entries, `shape_${i}_per_frame`) });
  }
  return { preset };
}

/**
 * The same preset in fewer characters: no comments, no indentation, no numbers that are the default anyway. For the few
 * files that are too long for a preset as they are.
 */
export function compactMilk(text: string): string {
  const entries = entriesOf(text);
  const defaults = new Map<string, number>(PRESET_VALUES.map((spec) => [spec.file, spec.default]));
  const parts = new Map<string, number>([...WAVE_VALUES.map((s) => [`w_${s.file}`, s.default] as const), ...SHAPE_VALUES.map((s) => [`s_${s.file}`, s.default] as const)]);
  const out: string[] = [];
  for (const [key, raw] of entries) {
    const code = /^(per_frame_init_|per_frame_|per_pixel_|per_vertex_|wave_\d+_(?:init|per_frame|per_point)|shape_\d+_(?:init|per_frame))\d+$/.test(key);
    if (code) out.push(`${key}=${withoutComment(raw).replace(/\s+/g, " ").trim()}`);
    else if (/^(warp|comp)_\d+$/.test(key)) out.push(`${key}=\`${raw.replace(/^\s*`/, "").replace(/\/\/.*$/, "").replace(/\s+/g, " ").trim()}`);
    else {
      const part = /^(wave|shape)code_\d+_(.+)$/.exec(key);
      const fallback = part ? parts.get(`${part[1][0]}_${part[2]}`) : defaults.get(key);
      if (fallback === undefined ? /version|^mv_|^bmotion/.test(key) : numberOf(raw) !== fallback || key.startsWith("mv_")) out.push(`${key}=${withoutComment(raw).trim()}`);
    }
  }
  return out.join("\n");
}
