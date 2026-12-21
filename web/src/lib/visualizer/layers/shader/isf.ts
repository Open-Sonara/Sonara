/**
 * ISF, the "Interactive Shader Format": GLSL ES 1.00 with a JSON comment in front that lists inputs and passes. The text
 * stays as it is; inputs take the layer's parameters in their order, and the sound comes in through `audio` and
 * `audioFFT` inputs. https://github.com/mrRay/ISF_Spec
 */
import { cleanText } from "../../scene/schema";
import { checkShader, tokenize, type Range, type Token } from "../../scene/shader-check";
import { addCost, addIssues, checkForeign, emptyPlan, guardedNote, issue, liftGlobals, MOST_PASSES, rangesOf, SAFE, type PlanPass, type ShaderPlan } from "./common";
import { Slots, type DeclaredParam } from "./declare";

export const ISF_START = /^\s*\/\*\s*\{/;

export interface IsfHeader {
  CREDIT?: unknown;
  DESCRIPTION?: unknown;
  CATEGORIES?: unknown;
  INPUTS?: unknown;
  PASSES?: unknown;
  IMPORTED?: unknown;
  PERSISTENT_BUFFERS?: unknown;
}

/** The JSON in the first comment. Many files have a comma too many, which is forgiven. */
export function readIsfHeader(code: string): IsfHeader | null {
  if (!ISF_START.test(code)) return null;
  const end = code.indexOf("*/");
  if (end < 0) return null;
  const text = code.slice(code.indexOf("{"), end);
  for (const attempt of [text, text.replace(/,(\s*[}\]])/g, "$1")]) {
    try {
      const value: unknown = JSON.parse(attempt);
      if (value && typeof value === "object" && !Array.isArray(value)) return value as IsfHeader;
    } catch {
      // The next attempt, or none.
    }
  }
  return null;
}

const UNIFORMS = `uniform vec2 RENDERSIZE;
uniform float TIME, TIMEDELTA;
uniform vec4 DATE;
uniform int FRAMEINDEX;
in vec2 vUv;
out vec4 sonaraColor;
#define isf_FragNormCoord vUv
#define vv_FragNormCoord vUv
#define isf_FragCoord gl_FragCoord
#define gl_FragColor sonaraColor
#define texture2D texture
#define texture2DRect texture
#define varying in
#define IMG_SIZE(i) vec2(textureSize(i, 0))
#define IMG_NORM_PIXEL(i, p) texture(i, p)
#define IMG_PIXEL(i, p) texture(i, (p) / vec2(textureSize(i, 0)))
#define IMG_THIS_NORM_PIXEL(i) texture(i, vUv)
#define IMG_THIS_PIXEL(i) texture(i, vUv)
`;
/** Words GLSL ES 3.00 took for itself, and built-in functions, which it doesn’t let anybody replace. */
const WORDS = ["sample", "smooth", "flat", "layout", "centroid", "patch", "resource", "buffer", "shared", "coherent", "restrict", "readonly", "writeonly", "subroutine"];
const FUNCTIONS = ["round", "roundEven", "trunc", "sinh", "cosh", "tanh", "asinh", "acosh", "atanh", "modf", "determinant", "inverse", "transpose", "outerProduct", "isnan", "isinf", "textureLod", "textureSize", "sign", "mod", "mix", "clamp", "min", "max", "step", "smoothstep", "fract", "abs", "length", "distance", "reflect", "refract", "radians", "degrees"];

const READ = { reads: 1, work: 8 };
const KNOWN = { IMG_NORM_PIXEL: READ, IMG_PIXEL: READ, IMG_THIS_NORM_PIXEL: READ, IMG_THIS_PIXEL: READ };

const main = (last: boolean, first: string) => `
#undef main
#undef gl_FragColor
${SAFE}void main() {
  sonaraColor = vec4(0.0, 0.0, 0.0, 1.0);
  ${first}
  sonaraMain();
  ${last ? "vec4 c = sonaraSafe(sonaraColor, 0.0, 1.0);\n  sonaraColor = vec4(c.rgb * c.a, c.a);" : "sonaraColor = sonaraSafe(sonaraColor, -4096.0, 4096.0);"}
}
`;

type Entry = Record<string, unknown>;
const list = (value: unknown): Entry[] => (Array.isArray(value) ? value.filter((v): v is Entry => Boolean(v) && typeof v === "object") : []);
const text = (value: unknown, max = 60) => (typeof value === "string" ? cleanText(value, max).trim() : "");
const num = (value: unknown, fallback: number) => (typeof value === "number" && Number.isFinite(value) ? value : typeof value === "boolean" ? Number(value) : fallback);
const pair = (value: unknown, fallback: [number, number]): [number, number] => (Array.isArray(value) ? [num(value[0], fallback[0]), num(value[1], fallback[1])] : fallback);
const rgba = (value: unknown) => [0, 1, 2, 3].map((i) => Math.max(0, Math.min(1, num(Array.isArray(value) ? value[i] : 1, 1))));
const hex = (value: unknown) => {
  const digits = rgba(value).map((c) => Math.round(c * 255).toString(16).padStart(2, "0"));
  return `#${digits.slice(0, digits[3] === "ff" ? 3 : 4).join("")}`;
};

/** Inputs that get the sound: name → which of the two pictures. */
export type IsfSound = "audio" | "audioFFT";

export interface IsfPlan extends ShaderPlan {
  sound: Record<string, IsfSound>;
}

export function planIsf(code: string): IsfPlan {
  const plan: IsfPlan = { ...emptyPlan("isf"), sound: {} };
  const header = readIsfHeader(code);
  if (!header) {
    plan.issues.push(issue(1, "The description in the first comment isn’t valid JSON."));
    return plan;
  }
  const lineOf = (name: string) => Math.max(1, code.slice(0, Math.max(0, code.indexOf(`"${name}"`))).split("\n").length);
  const slots = new Slots();
  const uniforms: string[] = [];
  /** Inputs without a parameter: they keep the value the author gave. */
  const fixed: Record<string, Range> = {};
  const left: string[] = [];
  for (const input of list(header.INPUTS)) {
    const name = text(input.NAME);
    const type = text(input.TYPE);
    if (!/^[A-Za-z]\w{0,59}$/.test(name)) continue;
    const line = lineOf(name);
    const base = { name, label: text(input.LABEL) || name, line };
    const put = (kind: Parameters<Slots["take"]>[0], glsl: string, param: Omit<DeclaredParam, "name" | "label" | "line" | "slots">) => {
      const taken = slots.take(kind, line, name, param.start.length === 2 ? 2 : 1);
      if (taken) {
        uniforms.push(`uniform ${glsl} ${name};`);
        slots.params.push({ ...base, slots: taken, ...param });
        return;
      }
      // More than a layer has room for: the rest stays as the author set it.
      slots.problems.pop();
      const value = kind === "color" ? rgba(input.DEFAULT) : (param.start as number[]);
      uniforms.push(kind === "image" ? `uniform ${glsl} ${name};` : `const ${glsl} ${name} = ${glsl}(${value.map((v) => (glsl === "bool" ? v !== 0 : glsl === "int" ? v : v.toFixed(6))).join(", ")});`);
      if (kind === "number" && value.length === 1) fixed[name] = [value[0], value[0]];
      left.push(base.label);
    };
    if (type === "float") {
      const [a, b] = [num(input.MIN, 0), num(input.MAX, 1)];
      const [min, max] = [Math.min(a, b), Math.max(a, b)];
      put("number", "float", { type: "float", min: [min], max: [max], start: [Math.max(min, Math.min(max, num(input.DEFAULT, (min + max) / 2)))] });
    } else if (type === "bool") put("number", "bool", { type: "bool", min: [0], max: [1], start: [num(input.DEFAULT, 0) ? 1 : 0] });
    else if (type === "event") {
      // A press of a button: here the beat presses it.
      uniforms.push(`uniform bool ${name};`);
      slots.params.push({ ...base, slots: [], type: "event", min: [], max: [], start: [] });
    } else if (type === "long" && !Array.isArray(input.VALUES) && input.MAX !== undefined) {
      const [a, b] = [Math.round(num(input.MIN, 0)), Math.round(num(input.MAX, 1))];
      put("number", "int", { type: "int", min: [Math.min(a, b)], max: [Math.max(a, b)], start: [Math.round(num(input.DEFAULT, a))] });
    } else if (type === "long") {
      const values = (Array.isArray(input.VALUES) && input.VALUES.length ? input.VALUES : [0, 1]).map((v) => Math.round(num(v, 0)));
      const labels = Array.isArray(input.LABELS) ? input.LABELS : [];
      const choices = values.map((value, i) => ({ value, label: text(labels[i]) || String(value) }));
      put("number", "int", { type: "choice", min: [0], max: [choices.length - 1], choices, start: [Math.round(num(input.DEFAULT, values[0]))] });
    } else if (type === "point2D") {
      const min = pair(input.MIN, [0, 0]);
      const max = pair(input.MAX, [1, 1]);
      put("number", "vec2", { type: "vec2", min, max, start: pair(input.DEFAULT, [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2]) });
    } else if (type === "color") put("color", "vec4", { type: "color", size: 4, min: [], max: [], start: hex(input.DEFAULT) });
    // The cover is the one picture that is always there.
    else if (type === "image") put("image", "sampler2D", { type: "image", min: [], max: [], start: slots.params.some((p) => p.type === "image") ? "" : "artwork" });
    else if (type === "audio" || type === "audioFFT") {
      uniforms.push(`uniform sampler2D ${name};`);
      plan.sound[name] = type;
    } else plan.issues.push(issue(line, `Sonara doesn’t know inputs of the type “${type.slice(0, 30)}”.`));
  }
  for (const p of slots.problems) plan.issues.push(issue(p.line, p.message));
  plan.params = slots.params;
  if (left.length) plan.notes.push(`It has more settings than a layer can hold: ${left.join(", ")} stay${left.length === 1 ? "s" : ""} as the author set ${left.length === 1 ? "it" : "them"}.`);

  const imported = header.IMPORTED;
  if (imported && typeof imported === "object" && Object.keys(imported).length) {
    const names = Array.isArray(imported) ? list(imported).map((i) => text(i.NAME)) : Object.keys(imported);
    for (const name of names.filter((n) => /^[A-Za-z]\w*$/.test(n)).slice(0, 8)) uniforms.push(`uniform sampler2D ${name};`);
    plan.notes.push("It loads pictures of its own, which aren’t part of the code; they stay empty.");
  }

  const kept = new Set((Array.isArray(header.PERSISTENT_BUFFERS) ? header.PERSISTENT_BUFFERS : []).filter((n): n is string => typeof n === "string"));
  const steps = list(header.PASSES);
  if (!steps.length) steps.push({});
  if (steps.length > MOST_PASSES) plan.issues.push(issue(lineOf("PASSES"), `${MOST_PASSES} passes are possible, this has ${steps.length}.`));
  const targets = [...new Set(steps.map((s) => text(s.TARGET)).filter((n) => /^[A-Za-z]\w*$/.test(n)))];
  for (const name of targets) uniforms.push(`uniform sampler2D ${name};`);

  // What the compiler gets is GLSL ES 3.00: names it needs for itself are called something else.
  const first = checkShader(code, { entry: ["main"], defines: { PASSINDEX: 0 }, guard: 8 });
  const plain = new Set((tokenize(code) as Token[]).filter((t) => t.kind === "name").map((t) => t.text));
  const renames = [...WORDS.filter((w) => plain.has(w)), ...FUNCTIONS.filter((f) => first.functions.has(f))];
  if (plain.has("varying")) plan.issues.push(issue(code.split("\n").findIndex((l) => /\bvarying\b/.test(l)) + 1, "This shader needs a second file (a vertex shader), which Sonara can’t use."));
  const ranges = { FRAMEINDEX: [0, 1e9] as const, ...fixed, ...rangesOf(plan.params) };

  const lifted = liftGlobals(code);
  for (const name of [...targets, ...slots.params.filter((p) => p.type === "image").map((p) => p.name)]) if (plain.has(`_${name}_imgRect`)) uniforms.push(`#define _${name}_imgRect vec4(0.0, 0.0, 1.0, 1.0)`);

  steps.slice(0, MOST_PASSES).forEach((step, i, all) => {
    const target = text(step.TARGET);
    const shown = i === all.length - 1;
    const report = checkForeign(lifted.text, { entry: ["main"], known: KNOWN, defines: { PASSINDEX: i }, ranges });
    addIssues(plan, report.issues);
    if (!report.functions.has("main") && !report.issues.length) plan.issues.push(issue(1, "The code needs a function “void main()”."));
    if (report.guarded.length && i === 0) plan.notes.push(guardedNote(report.guarded));
    const size = { width: sizeOf(step.WIDTH), height: sizeOf(step.HEIGHT) };
    const pass: PlanPass = {
      name: target || (shown ? "main" : `pass${i}`),
      body: report.text,
      before: `#define PASSINDEX ${i}\n${UNIFORMS}${uniforms.join("\n")}\n${renames.map((w) => `#define ${w} isf_${w}\n`).join("")}${report.counters ? `${report.counters}\n` : ""}#define main sonaraMain\n`,
      main: main(shown && !target, lifted.first),
      raw: true,
      scale: 1,
      ...(size.width || size.height ? { size } : {}),
      feedback: num(step.PERSISTENT, 0) !== 0 || kept.has(target) || report.names.has(target),
      cost: report.cost,
    };
    plan.passes.push(pass);
    addCost(plan, report.cost, 1);
  });
  return plan;
}

/** "$WIDTH / 4.0", "floor($HEIGHT * $detail)", or a number. */
function sizeOf(value: unknown): Token[] | null {
  if (typeof value === "number") return tokenize(String(value)) as Token[];
  return typeof value === "string" && value.trim() && value.length < 200 ? (tokenize(value).filter((t) => t.kind !== "directive") as Token[]) : null;
}
