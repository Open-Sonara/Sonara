/** What the three kinds of shader code have in common: the plan's shape, sections, checks of foreign code. */
import { checkShader, tokenize, type Range, type ShaderCost, type ShaderIssue, type ShaderReport, type Token } from "../../scene/shader-check";
import type { DeclaredParam } from "./declare";

export type Dialect = "sonara" | "shadertoy" | "isf";

/** What a Shadertoy channel or another sampler shows. "pass:<name>": that pass. */
export type Channel = "audio" | "cover" | "noise" | "image" | "last" | "none" | `pass:${string}`;

export interface PlanPass {
  /** "main" is what one sees; the others are read by their names. */
  name: string;
  /** What to compile, with the lines of the person's text. */
  body: string;
  /** Before the body. */
  before: string;
  /** After it. */
  main: string;
  /** Without Sonara's uniforms and helpers. */
  raw: boolean;
  /** Of the layer's size. */
  scale: number;
  /** ISF: sizes as sums of $WIDTH, $HEIGHT and the shader's own numbers. */
  size?: { width: Token[] | null; height: Token[] | null };
  /** Reads its own last picture. */
  feedback: boolean;
  cost: ShaderCost;
}

export interface ShaderPlan {
  dialect: Dialect;
  params: DeclaredParam[];
  /** In the order they run; the last one is the picture. */
  passes: PlanPass[];
  /** Points of a grid that the code moves. */
  grid: { columns: number; rows: number; body: string; before: string } | null;
  /** Shadertoy: iChannel0 … 3. */
  channels: Channel[];
  /** Why it can't be run. Empty = go ahead. */
  issues: ShaderIssue[];
  /** What is different from what the author meant. Sentences for people. */
  notes: string[];
  /** All passes, for one pixel of the picture. */
  cost: ShaderCost;
}

export const MOST_PASSES = 4;
/** Rounds a loop without an end gets in shaders from elsewhere; fewer when there are loops in loops. */
const GUARDS = [256, 64, 24, 8];

const noCost = (): ShaderCost => ({ rounds: 0, reads: 0, work: 0, size: 0 });
export function emptyPlan(dialect: Dialect): ShaderPlan {
  return { dialect, params: [], passes: [], grid: null, channels: [], issues: [], notes: [], cost: noCost() };
}
export function issue(line: number, message: string, code: ShaderIssue["code"] = "directive"): ShaderIssue {
  return { line, code, message };
}

/** Numbers that aren't any would spread through everything that is blended with them, and stay in feedback for good. */
export const SAFE = `
vec4 sonaraSafe(vec4 c, float least, float most) { return clamp(mix(c, vec4(0.0), isnan(c)), least, most); }
`;

// Sections ------------------------------------------------------------------------------------------------------------

export interface Section {
  kind: "pass" | "vertex";
  name: string;
  /** Words behind the name. */
  more: string[];
  line: number;
  /** Its own lines and the shared ones; the others are empty. */
  text: string;
}

const PRAGMA = /^\s*#\s*pragma\s+(pass|vertex|common)\b(.*)$/;

/** Cuts the text at its `#pragma` lines. Without any, there is one pass "main". */
export function sectionsOf(code: string, issues: ShaderIssue[]): Section[] {
  const lines = code.split("\n");
  const owners: number[] = [];
  const sections: Section[] = [];
  // −1: shared by all.
  let owner = -1;
  const kept = lines.map((line, i) => {
    const [, what, rest = ""] = PRAGMA.exec(line) ?? [];
    if (!what) {
      owners.push(owner);
      return line;
    }
    const more = rest.replace(/\/\/.*/, "").trim().split(/\s+/).filter(Boolean);
    if (what === "common") owner = -1;
    else {
      owner = sections.length;
      const name = what === "pass" ? (more.shift() ?? "") : "";
      if (what === "pass" && !/^[A-Za-z]\w{0,39}$/.test(name)) issues.push(issue(i + 1, "A pass needs a name: #pragma pass glow 0.5"));
      if (sections.some((s) => s.kind === what && s.name === name)) issues.push(issue(i + 1, what === "vertex" ? "There can be only one #pragma vertex." : `There are two passes with the name “${name}”.`));
      sections.push({ kind: what as Section["kind"], name, more, line: i + 1, text: "" });
    }
    owners.push(owner);
    return "";
  });
  if (!sections.length) return [{ kind: "pass", name: "main", more: [], line: 1, text: kept.join("\n") }];
  sections.forEach((s, k) => (s.text = kept.map((line, i) => (owners[i] === -1 || owners[i] === k ? line : "")).join("\n")));
  const passes = sections.filter((s) => s.kind === "pass");
  if (!passes.some((s) => s.name === "main")) {
    if (!passes.length) sections.push({ kind: "pass", name: "main", more: [], line: 1, text: kept.map((line, i) => (owners[i] === -1 ? line : "")).join("\n") });
    else issues.push(issue(passes.at(-1)!.line, "The pass that draws the picture is missing: #pragma pass main"));
  }
  if (passes.length > MOST_PASSES) issues.push(issue(passes[MOST_PASSES].line, `${MOST_PASSES} passes are possible, this has ${passes.length}.`));
  // The picture comes last, whatever stands where.
  return [...sections.filter((s) => s.name !== "main"), ...sections.filter((s) => s.name === "main")];
}

/** Ranges of declared numbers, so loops may count up to them. */
export function rangesOf(params: readonly DeclaredParam[]): Record<string, Range> {
  const out: Record<string, Range> = {};
  for (const p of params) {
    if (p.type === "float" || p.type === "int") out[p.name] = [p.min[0], p.max[0]];
    else if (p.type === "choice") out[p.name] = [0, p.choices!.length - 1];
  }
  return out;
}

/** Why a shader isn't read any further: limits on rounds don't change those. */
const REFUSED = new Set<ShaderIssue["code"]>(["length", "size", "recursion", "brackets"]);

/**
 * Checks code from elsewhere: loops nobody can count get a limit, a lower one where they are nested. Only loops make
 * it check again; a shader it refused for its length or its macros stays refused without the same work once more.
 */
export function checkForeign(text: string, options: Parameters<typeof checkShader>[1]): ShaderReport {
  let report = checkShader(text, options);
  for (const guard of GUARDS) {
    if (report.issues.some((i) => REFUSED.has(i.code))) break;
    if (!report.issues.some((i) => i.code === "endless" || i.code === "rounds" || i.code === "reads")) break;
    report = checkShader(text, { ...options, guard });
    if (!report.guarded.length) break;
  }
  return report;
}

export function addCost(plan: ShaderPlan, cost: ShaderCost, scale: number): void {
  const area = scale * scale;
  plan.cost.rounds += cost.rounds * area;
  plan.cost.reads += cost.reads * area;
  plan.cost.work += cost.work * area;
  plan.cost.size += cost.size;
}

const TYPES = /^(?:float|int|uint|bool|[iub]?vec[234]|mat[234](?:x[234])?)$/;
const PLAIN = new Set(["true", "false", "abs", "sign", "floor", "ceil", "fract", "mod", "min", "max", "clamp", "mix", "step", "smoothstep", "sin", "cos", "tan", "asin", "acos", "atan", "pow", "exp", "log", "exp2", "log2", "sqrt", "inversesqrt", "radians", "degrees", "length", "distance", "dot", "cross", "normalize"]);

/**
 * `float wave = sin(TIME);` outside of functions: older GLSL took it, GLSL ES 3.00 wants constants there. The variable
 * stays where it is, its first value moves to `first`, to be set when the picture begins.
 */
export function liftGlobals(text: string): { text: string; first: string } {
  const words = tokenize(text);
  const first: string[] = [];
  const cuts: [from: number, to: number][] = [];
  const constants = new Set<string>();
  let asides = 0;
  let depth = 0;
  for (let i = 0; i < words.length; i += 1) {
    const word = words[i];
    if (word.kind === "directive") {
      asides += /^if/.test(word.name) ? 1 : word.name === "endif" ? -1 : 0;
      continue;
    }
    depth += /^[({[]$/.test(word.text) ? 1 : /^[)}\]]$/.test(word.text) ? -1 : 0;
    const before = words[i - 1];
    if (depth !== 0 || !TYPES.test(word.text) || (before && before.kind !== "directive" && ![";", "}", "const", "highp", "mediump", "lowp"].includes(before.text))) continue;
    const fixed = before?.kind === "name" && before.text === "const";
    // One declaration after the other, up to the semicolon.
    let at = i + 1;
    for (;;) {
      const name = words[at] as Token | undefined;
      const sign = words[at + 1] as Token | undefined;
      if (name?.kind !== "name" || sign?.kind !== "sign" || (sign.text !== "=" && sign.text !== "," && sign.text !== ";")) break;
      const value: Token[] = [];
      let open = 0;
      let end = at + (sign.text === "=" ? 2 : 1);
      for (; end < words.length; end += 1) {
        const next = words[end];
        if (next.kind === "directive" || (open === 0 && (next.text === "," || next.text === ";"))) break;
        open += /^[([{]$/.test(next.text) ? 1 : /^[)\]}]$/.test(next.text) ? -1 : 0;
        value.push(next);
      }
      const constant = value.every((w, k) => w.kind !== "name" || TYPES.test(w.text) || PLAIN.has(w.text) || constants.has(w.text) || value[k - 1]?.text === ".");
      if (sign.text === "=" && (constant || fixed)) constants.add(name.text);
      else if (sign.text === "=" && asides === 0 && value.length) {
        const last = value[value.length - 1];
        cuts.push([sign.at, last.at + last.text.length]);
        first.push(`${name.text} = ${value.map((w) => w.text).join(" ")};`);
      }
      const stop = words[end];
      if (stop?.kind !== "sign" || stop.text !== ",") break;
      at = end + 1;
    }
  }
  let out = text;
  for (const [from, to] of cuts.reverse()) out = out.slice(0, from) + out.slice(from, to).replace(/[^\n]/g, " ") + out.slice(to);
  return { text: out, first: first.join(" ") };
}

/** Adds what a check found, each thing once: the shared part is read again with every pass. */
export function addIssues(plan: ShaderPlan, found: readonly ShaderIssue[]): void {
  for (const i of found) if (!plan.issues.some((k) => k.line === i.line && k.message === i.message)) plan.issues.push(i);
}

export function guardedNote(lines: readonly number[]): string {
  return `${lines.length === 1 ? `The loop in line ${lines[0]} has` : `The loops in lines ${lines.join(", ")} have`} no fixed end and ${lines.length === 1 ? "stops" : "stop"} after a while.`;
}
