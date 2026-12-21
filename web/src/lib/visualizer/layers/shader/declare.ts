/**
 * Values that shader code asks for by itself: `uniform float twist; // "Twist" 0..4 = 1.5`. The layer has a fixed set of
 * parameters (p1 … p12, colors, images), so a preset stays plain data that the server knows how to check; what a line
 * like this adds is the name, the range and what the value starts with. The document holds 0–1 for numbers.
 */
import { COLOR_REF, normalizeHex } from "../../scene/color";
import type { ParamValues } from "../../scene/schema";

export type DeclaredType = "float" | "int" | "bool" | "choice" | "vec2" | "color" | "gradient" | "image" | "event";

export interface DeclaredParam {
  /** The uniform's name. */
  name: string;
  label: string;
  type: DeclaredType;
  /** Parameters of the layer that hold it: one, or two for a point. */
  slots: string[];
  /** For numbers: what 0 and 1 stand for, for each slot. */
  min: number[];
  max: number[];
  /** A number or point (true and false are 1 and 0), a color, or an image reference. Gradients: a list of colors. */
  start: number[] | string | string[];
  choices?: { value: number; label: string }[];
  /** Parts of a color uniform: 3 or 4. */
  size?: 3 | 4;
  /** Where it's declared, from 1. */
  line: number;
}

export const NUMBER_SLOTS = 12;
export const COLOR_SLOTS = ["color_a", "color_b", "color_c", "color_d"] as const;
export const IMAGE_SLOTS = ["image", "image_b"] as const;
export const MOST_DECLARED = 16;

/** A number of the document (0–1) as the shader gets it. */
export function fromSlot(param: DeclaredParam, value: number, part = 0): number {
  const at = param.min[part] + (param.max[part] - param.min[part]) * value;
  if (param.type === "bool") return value >= 0.5 ? 1 : 0;
  if (param.type === "choice") return param.choices![Math.min(param.choices!.length - 1, Math.floor(value * param.choices!.length))].value;
  return param.type === "int" ? Math.round(at) : at;
}

/** The other way: what to write into the document for a value of the shader's. */
export function toSlot(param: DeclaredParam, value: number, part = 0): number {
  if (param.type === "choice") {
    const at = Math.max(0, param.choices!.findIndex((c) => c.value === value));
    // The middle of its share, so nothing tips over when it's rounded.
    return round((at + 0.5) / param.choices!.length);
  }
  const span = param.max[part] - param.min[part];
  return span === 0 ? 0 : round(Math.max(0, Math.min(1, (value - param.min[part]) / span)));
}
const round = (x: number) => Math.round(x * 1e6) / 1e6;

/** What a layer's `params` need so that everything starts as the code says. */
export function startValues(params: readonly DeclaredParam[]): ParamValues {
  const out: ParamValues = {};
  for (const p of params) {
    if (p.type === "gradient") out[p.slots[0]] = (p.start as string[]).map((color, i, all) => ({ at: all.length > 1 ? round(i / (all.length - 1)) : 0, color }));
    else if (typeof p.start === "string") out[p.slots[0]] = p.start;
    else p.slots.forEach((slot, i) => (out[slot] = toSlot(p, (p.start as number[])[i], i)));
  }
  return out;
}

/** Gives out the layer's parameters, one after the other. */
export class Slots {
  readonly params: DeclaredParam[] = [];
  readonly problems: { line: number; message: string }[] = [];
  private readonly used = new Set<string>();

  /** `wanted`: a slot by name, for code that must keep its places when something is added in front. */
  take(kind: "number" | "color" | "gradient" | "image", line: number, name: string, count = 1, wanted?: string): string[] | null {
    const all: readonly string[] = kind === "number" ? Array.from({ length: NUMBER_SLOTS }, (_, i) => `p${i + 1}`) : kind === "color" ? COLOR_SLOTS : kind === "image" ? IMAGE_SLOTS : ["colors"];
    const from = wanted ? all.indexOf(wanted) : 0;
    const free = from < 0 ? [] : all.slice(from).filter((s) => !this.used.has(s));
    if (free.length < count || (wanted && free[0] !== wanted) || this.params.length >= MOST_DECLARED) {
      const what = kind === "number" ? `${NUMBER_SLOTS} numbers` : kind === "color" ? `${COLOR_SLOTS.length} colors` : kind === "image" ? `${IMAGE_SLOTS.length} images` : "one gradient";
      this.problems.push({ line, message: wanted ? `“${wanted}” can’t be used for “${name}”.` : `“${name}” is one too many: a shader can ask for ${what}, ${MOST_DECLARED} values together.` });
      return null;
    }
    const slots = free.slice(0, count);
    for (const slot of slots) this.used.add(slot);
    return slots;
  }
}

const LINE = /^\s*uniform\s+(?:(?:lowp|mediump|highp)\s+)?(float|int|bool|vec2|vec3|vec4|sampler2D)\s+([A-Za-z]\w*)\s*;[ \t]*(?:\/\/(.*))?$/;
const NUMBER = String.raw`-?(?:\d+(?:\.\d+)?|\.\d+)`;
const RANGE = new RegExp(String.raw`(${NUMBER})\s*\.\.\s*(${NUMBER})`);
const words = (name: string) => {
  const text = name
    .replace(/^u_?(?=[A-Z_])|^_+/, "")
    .replace(/_+/g, " ")
    .replace(/([a-z\d])([A-Z])/g, "$1 $2")
    .trim();
  return text ? text[0].toUpperCase() + text.slice(1).toLowerCase() : name;
};

/** Reads the annotated uniforms of a text, in order. `given`: names that are uniforms already. */
export function readDeclared(text: string, slots: Slots, given: ReadonlySet<string> = new Set()): void {
  const seen = new Set<string>();
  text
    // Commented out is commented out; the lines stay where they are.
    .replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, " "))
    .split("\n")
    .forEach((raw, i) => {
      const [, type, name, comment = ""] = LINE.exec(raw) ?? [];
      if (!type || seen.has(name) || given.has(name)) return;
      seen.add(name);
      const line = i + 1;
      const [, label = "", wanted, tail] = /^\s*(?:"([^"]{1,60})")?\s*(?:@([a-z]\w*))?\s*(.*)$/.exec(comment)!;
      const [, before = "", start = ""] = /^([^=]*)(?:=\s*(.*?))?\s*$/.exec(tail) ?? [];
      const base = { name, label: label.trim() || words(name), line };
      const numbers = (start.match(new RegExp(NUMBER, "g")) ?? []).map(Number);

      if (type === "sampler2D") {
        const image = /^(?:artwork|cover)$/.test(start) || /\bimage\b/.test(before) || (!start && !/\bgradient\b/.test(before));
        const taken = slots.take(image ? "image" : "gradient", line, name, 1, wanted);
        if (!taken) return;
        const colors = start.split(/[\s,]+/).filter((c) => COLOR_REF.test(c) || normalizeHex(c));
        slots.params.push(image ? { ...base, type: "image", slots: taken, min: [], max: [], start: start ? "artwork" : "" } : { ...base, type: "gradient", slots: taken, min: [], max: [], start: colors.length ? colors.slice(0, 8) : ["palette:0", "palette:1", "palette:2"] });
      } else if (type === "vec3" || type === "vec4") {
        const taken = slots.take("color", line, name, 1, wanted);
        if (!taken) return;
        const color = COLOR_REF.test(start) ? start : normalizeHex(start);
        slots.params.push({ ...base, type: "color", size: type === "vec3" ? 3 : 4, slots: taken, min: [], max: [], start: color ?? `palette:${COLOR_SLOTS.indexOf(taken[0] as (typeof COLOR_SLOTS)[number])}` });
      } else if (type === "bool") {
        const taken = slots.take("number", line, name, 1, wanted);
        if (taken) slots.params.push({ ...base, type: "bool", slots: taken, min: [0], max: [1], start: [/^(?:true|on|yes|1)/.test(start) ? 1 : 0] });
      } else if (type === "int" && before.includes("|")) {
        const taken = slots.take("number", line, name, 1, wanted);
        const choices = before.split("|").map((c, value) => ({ value, label: c.trim().slice(0, 60) || String(value) }));
        if (taken) slots.params.push({ ...base, type: "choice", slots: taken, min: [0], max: [choices.length - 1], choices, start: [Math.min(choices.length - 1, Math.max(0, Math.round(numbers[0] ?? 0)))] });
      } else {
        const count = type === "vec2" ? 2 : 1;
        const taken = slots.take("number", line, name, count, wanted);
        if (!taken) return;
        const [, a, b] = RANGE.exec(before) ?? [undefined, count === 2 ? -1 : 0, 1];
        const [least, most] = [Math.min(Number(a), Number(b)), Math.max(Number(a), Number(b))];
        const first = taken.map((_, k) => Math.max(least, Math.min(most, numbers[k] ?? numbers[0] ?? (count === 2 ? (least + most) / 2 : type === "int" ? least : (least + most) / 2))));
        slots.params.push({ ...base, type: type === "vec2" ? "vec2" : (type as "float" | "int"), slots: taken, min: taken.map(() => least), max: taken.map(() => most), start: first });
      }
    });
}
