/**
 * What a layer, effect or node can be set to, as data: editors, the server's check, the documentation and the engine's
 * own reading all come from the same list. Write lists with the helpers below; their keys are typed, so
 * `params.num("gapp")` doesn't compile.
 */
import { COLOR_REF, normalizeHex } from "./color";
import { byteLength, LIMITS } from "./limits";

export interface GradientStop {
  /** 0–1. */
  at: number;
  color: string;
}
export interface BandRange {
  /** Hz. */
  from: number;
  to: number;
}
export type ParamValue = number | boolean | string | GradientStop[] | BandRange;
export type ParamValues = Record<string, ParamValue>;

export interface Choice {
  value: string;
  label: string;
}

interface Base<K extends string> {
  key: K;
  label: string;
  help?: string;
  /** Heading it stands under in an editor. */
  group?: string;
  /** Hidden until somebody asks for more. */
  advanced?: boolean;
  /** Mappings, the graph and timelines may move it. */
  animatable?: boolean;
  /** 0–1: how much a jump over the whole range changes the brightness of the whole picture. For the flashing floor. */
  flash?: number;
  /** Only shown while another parameter has one of these values. */
  show_if?: { key: string; values: (string | boolean)[] };
}

export interface NumberParam<K extends string = string> extends Base<K> {
  type: "number" | "integer";
  default: number;
  min: number;
  max: number;
  step: number;
  /** "%", "Hz", "s", "°", "px" … after the number. */
  unit?: string;
}
export interface BooleanParam<K extends string = string> extends Base<K> {
  type: "boolean";
  default: boolean;
}
export interface ChoiceParam<K extends string = string> extends Base<K> {
  type: "choice";
  default: string;
  choices: readonly Choice[];
}
export interface ColorParam<K extends string = string> extends Base<K> {
  type: "color";
  default: string;
}
export interface GradientParam<K extends string = string> extends Base<K> {
  type: "gradient";
  default: GradientStop[];
}
export interface TextParam<K extends string = string> extends Base<K> {
  type: "text";
  default: string;
  max_length: number;
}
export interface ImageParam<K extends string = string> extends Base<K> {
  type: "image";
  /** "" (none), "artwork" (the song's cover) or "asset:<id>". */
  default: string;
}
export interface BandParam<K extends string = string> extends Base<K> {
  type: "band";
  default: BandRange;
}
export interface CodeParam<K extends string = string> extends Base<K> {
  type: "code";
  default: string;
  language: "glsl" | "milk";
}

export type ParamSpec<K extends string = string> =
  | NumberParam<K>
  | BooleanParam<K>
  | ChoiceParam<K>
  | ColorParam<K>
  | GradientParam<K>
  | TextParam<K>
  | ImageParam<K>
  | BandParam<K>
  | CodeParam<K>;

export type ParamList = readonly ParamSpec[];

/** The keys of the parameters of some types in a list (any string for an untyped list). */
export type KeyOf<P extends ParamList, T extends ParamSpec["type"]> = P[number] extends infer S
  ? S extends { type: infer U; key: infer K extends string }
    ? [T & U] extends [never]
      ? never
      : K
    : never
  : never;

type Extra<S> = Partial<Omit<S, "key" | "label" | "type" | "default">>;

function stepFor(min: number, max: number): number {
  const span = max - min;
  return span <= 2 ? 0.01 : span <= 20 ? 0.1 : span <= 200 ? 1 : span <= 2000 ? 5 : 10;
}

export function number<K extends string>(key: K, label: string, fallback: number, min: number, max: number, extra: Extra<NumberParam> = {}): NumberParam<K> & { type: "number" } {
  return { key, label, type: "number", default: fallback, min, max, step: extra.step ?? stepFor(min, max), animatable: true, ...extra };
}
export function integer<K extends string>(key: K, label: string, fallback: number, min: number, max: number, extra: Extra<NumberParam> = {}): NumberParam<K> & { type: "integer" } {
  return { key, label, type: "integer", default: fallback, min, max, step: extra.step ?? 1, ...extra };
}
export function boolean<K extends string>(key: K, label: string, fallback: boolean, extra: Extra<BooleanParam> = {}): BooleanParam<K> {
  return { key, label, type: "boolean", default: fallback, ...extra };
}
export function choice<K extends string>(key: K, label: string, fallback: string, choices: Record<string, string>, extra: Extra<ChoiceParam> = {}): ChoiceParam<K> {
  return { key, label, type: "choice", default: fallback, choices: Object.entries(choices).map(([value, text]) => ({ value, label: text })), ...extra };
}
export function color<K extends string>(key: K, label: string, fallback: string, extra: Extra<ColorParam> = {}): ColorParam<K> {
  return { key, label, type: "color", default: fallback, ...extra };
}
export function gradient<K extends string>(key: K, label: string, colors: string[], extra: Extra<GradientParam> = {}): GradientParam<K> {
  return { key, label, type: "gradient", default: colors.map((c, i) => ({ at: colors.length > 1 ? round(i / (colors.length - 1)) : 0, color: c })), ...extra };
}
export function text<K extends string>(key: K, label: string, fallback: string, extra: Extra<TextParam> = {}): TextParam<K> {
  return { key, label, type: "text", default: fallback, max_length: extra.max_length ?? LIMITS.text, ...extra };
}
export function image<K extends string>(key: K, label: string, fallback = "", extra: Extra<ImageParam> = {}): ImageParam<K> {
  return { key, label, type: "image", default: fallback, ...extra };
}
export function band<K extends string>(key: K, label: string, from: number, to: number, extra: Extra<BandParam> = {}): BandParam<K> {
  return { key, label, type: "band", default: { from, to }, ...extra };
}
export function code<K extends string>(key: K, label: string, fallback: string, extra: Extra<CodeParam> = {}): CodeParam<K> {
  return { key, label, type: "code", default: fallback, language: extra.language ?? "glsl", ...extra };
}

// ---------------------------------------------------------------------------------------------------------------------
// Checking values

/** Says what was changed: a path-free sentence part; the caller knows where. */
export type Remark = (code: "type" | "range" | "choice" | "color" | "length" | "size" | "image", detail: string) => void;

const NO_REMARK: Remark = () => undefined;
export const IMAGE_REF = /^(?:|artwork|asset:[a-zA-Z0-9_-]{1,64})$/;

/** Six decimals are plenty, and what was rounded once stays the same the next time. */
export function round(value: number): number {
  return Math.round(value * 1e6) / 1e6 + 0;
}

export function cloneValue(value: ParamValue): ParamValue {
  if (Array.isArray(value)) return value.map((s) => ({ ...s }));
  return typeof value === "object" ? { ...value } : value;
}

export function defaultsOf(specs: ParamList): ParamValues {
  const out: ParamValues = {};
  for (const spec of specs) out[spec.key] = cloneValue(spec.default);
  return out;
}

export function cleanNumber(value: unknown, spec: Pick<NumberParam, "type" | "default" | "min" | "max">, remark: Remark = NO_REMARK): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    remark("type", "is not a number");
    return spec.default;
  }
  const whole = spec.type === "integer" ? Math.round(value) : value;
  const clamped = Math.max(spec.min, Math.min(spec.max, whole));
  if (clamped !== whole) remark("range", `must be ${spec.min} to ${spec.max}`);
  return round(clamped);
}

/** Text without control characters (line breaks stay where `lines`), cut to a length. */
export function cleanText(value: unknown, max: number, remark: Remark = NO_REMARK, lines = false): string {
  if (typeof value !== "string") {
    remark("type", "is not text");
    return "";
  }
  const plain = value.replace(lines ? /[\u0000-\u0008\u000b-\u001f\u007f\u2028\u2029]/g : /[\u0000-\u001f\u007f\u2028\u2029]/g, lines ? "" : " ");
  const cut = plain.slice(0, max);
  if (cut.length < plain.length) remark("length", `is longer than ${max} characters`);
  // Half a pair at the cut isn't text any more.
  return cut.replace(/[\ud800-\udbff]$/, "");
}

export function cleanColor(value: unknown, fallback: string, remark: Remark = NO_REMARK): string {
  if (typeof value === "string") {
    const ref = value.trim().toLowerCase();
    if (COLOR_REF.test(ref)) return normalizeHex(ref) ?? ref;
    const hex = normalizeHex(value);
    if (hex) return hex;
  }
  remark("color", "is not a color");
  return fallback;
}

function cleanGradient(value: unknown, spec: GradientParam, remark: Remark): GradientStop[] {
  if (!Array.isArray(value)) {
    remark("type", "is not a list of colors");
    return cloneValue(spec.default) as GradientStop[];
  }
  const stops: GradientStop[] = [];
  for (const raw of value.slice(0, LIMITS.gradient_stops)) {
    const stop = raw as { at?: unknown; color?: unknown } | null;
    if (!stop || typeof stop !== "object") continue;
    if (typeof stop.at !== "number" || !Number.isFinite(stop.at)) continue;
    const c = cleanColor(stop.color, "");
    if (c) stops.push({ at: round(Math.max(0, Math.min(1, stop.at))), color: c });
  }
  if (value.length > LIMITS.gradient_stops) remark("size", `has more than ${LIMITS.gradient_stops} colors`);
  if (!stops.length) {
    remark("color", "has no usable colors");
    return cloneValue(spec.default) as GradientStop[];
  }
  return stops.sort((a, b) => a.at - b.at);
}

function cleanBand(value: unknown, spec: BandParam, remark: Remark): BandRange {
  const raw = value as Partial<BandRange> | null;
  if (!raw || typeof raw !== "object" || typeof raw.from !== "number" || typeof raw.to !== "number" || !Number.isFinite(raw.from) || !Number.isFinite(raw.to)) {
    remark("type", "is not a frequency range");
    return { ...spec.default };
  }
  const a = Math.round(Math.max(20, Math.min(20_000, raw.from)));
  const b = Math.round(Math.max(20, Math.min(20_000, raw.to)));
  const from = Math.min(a, b, 19_999);
  return { from, to: Math.max(a, b, from + 1) };
}

/** Turns whatever a document says into a value of the parameter's type and range. Never throws. */
export function cleanValue(spec: ParamSpec, value: unknown, remark: Remark = NO_REMARK): ParamValue {
  switch (spec.type) {
    case "number":
    case "integer":
      return cleanNumber(value, spec, remark);
    case "boolean":
      if (typeof value === "boolean") return value;
      remark("type", "is not on or off");
      return spec.default;
    case "choice":
      if (typeof value === "string" && spec.choices.some((c) => c.value === value)) return value;
      remark("choice", "is not one of the choices");
      return spec.default;
    case "color":
      return cleanColor(value, spec.default, remark);
    case "gradient":
      return cleanGradient(value, spec, remark);
    case "text":
      return typeof value === "string" ? cleanText(value, spec.max_length, remark, true) : cleanText(spec.default, spec.max_length, remark, true);
    case "image":
      if (typeof value === "string" && IMAGE_REF.test(value)) return value;
      remark("image", "is not an image of this preset");
      return spec.default;
    case "band":
      return cleanBand(value, spec, remark);
    case "code": {
      if (typeof value !== "string") {
        remark("type", "is not text");
        return spec.default;
      }
      const plain = value.replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "");
      if (byteLength(plain) <= LIMITS.code_bytes) return plain;
      remark("size", `is longer than ${LIMITS.code_bytes / 1024} KB`);
      return spec.default;
    }
  }
}
