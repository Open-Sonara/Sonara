/**
 * Reads shader text before the graphics driver gets it: which loops can't end, how many rounds and texture reads one
 * pixel costs, whether it grows without limit when macros and functions are written out. A shader that hangs the
 * graphics card takes the whole computer's picture with it, and there is no way to stop one that runs.
 *
 * This is one of several nets, not the only one: the layer also tries a shader on a small picture first, gives it fewer
 * pixels when it's slow, and the watchdog stops it when that isn't enough. Everything here only reads text.
 *
 * Knows as much GLSL as it needs: macros, functions, loops, constant sums. Mistakes in the language are left to the
 * driver, which explains them better.
 */
import { byteLength, LIMITS } from "./limits";

export const SHADER_LIMITS = {
  /** Words and signs, with macros written out. */
  tokens: 120_000,
  /** The same with every called function in the place of its call: what the driver's compiler has to chew on. */
  written_out: 600_000,
  /** Rounds of all loops for one pixel. */
  rounds: 65_536,
  /** Texture reads for one pixel. */
  reads: 4096,
  /** Entries of one array. */
  array: 1024,
  /** Points of the grid a vertex shader may move, per side. */
  grid: 256,
} as const;

/** What one pixel costs, roughly: `work` counts single sums. */
export interface ShaderCost {
  rounds: number;
  reads: number;
  work: number;
  /** Size when everything is written out. */
  size: number;
}

export type ShaderIssueCode = "length" | "directive" | "brackets" | "endless" | "rounds" | "reads" | "size" | "recursion" | "array";
export interface ShaderIssue {
  /** Counted from 1 in the text that was given. */
  line: number;
  code: ShaderIssueCode;
  /** A sentence for people. */
  message: string;
}

/** From the least to the most a number can be. */
export type Range = readonly [least: number, most: number];

export interface ShaderCheckOptions {
  /** Functions that run for each pixel; the first ones found count. Default: main, mainImage, draw. */
  entry?: readonly string[];
  /** Functions that are there beside the text, with what a call costs. */
  known?: Readonly<Record<string, Partial<ShaderCost>>>;
  /** Uniforms whose values stay in a range: `i < int(uDetail * 40.0)` has an end then. */
  ranges?: Readonly<Record<string, Range>>;
  /** Macros that are set before the text. */
  defines?: Readonly<Record<string, string | number>>;
  /**
   * Loops without a recognizable end stop after this many rounds instead of being refused: `ShaderReport.text` has the
   * changed text, with the same lines, and needs `ShaderReport.counters` before it. For shaders from elsewhere, whose
   * authors nobody can ask.
   */
  guard?: number;
}

export interface ShaderReport {
  /** Empty = may be compiled. */
  issues: ShaderIssue[];
  cost: ShaderCost;
  /** Every name in the text, macros written out. */
  names: ReadonlySet<string>;
  /** Names of its functions. */
  functions: ReadonlySet<string>;
  /** What to compile: the same text, unless `guard` had something to do. */
  text: string;
  /** Declarations `text` needs in front of it, on a line of their own; usually empty. */
  counters: string;
  /** Lines of the loops that got a limit from `guard`. */
  guarded: number[];
}

// Words ---------------------------------------------------------------------------------------------------------------

export interface Token {
  kind: "name" | "number" | "sign";
  text: string;
  line: number;
  /** Where it stands in the text; −1 when a macro brought it. */
  at: number;
}
interface Directive {
  kind: "directive";
  name: string;
  body: Token[];
  line: number;
}

const SIGNS = ["<<=", ">>=", "...", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "==", "!=", "<=", ">=", "&&", "||", "^^", "<<", ">>", "##"];

/** Splits text into words, numbers and signs, without comments. Lines that begin with # come as one entry. */
export function tokenize(text: string): (Token | Directive)[] {
  const out: (Token | Directive)[] = [];
  const { length } = text;
  let line = 1;
  let at = 0;
  let directive: Directive | null = null;
  let start = true;
  const put = (token: Token) => {
    if (directive) {
      if (!directive.name && token.kind === "name") directive.name = token.text;
      else directive.body.push(token);
    } else out.push(token);
  };
  while (at < length) {
    const c = text[at];
    if (c === "\n") {
      directive = null;
      start = true;
      line += 1;
      at += 1;
    } else if (c === "\\" && (text[at + 1] === "\n" || (text[at + 1] === "\r" && text[at + 2] === "\n"))) {
      // The line goes on.
      line += 1;
      at += text[at + 1] === "\r" ? 3 : 2;
    } else if (c === "/" && text[at + 1] === "/") {
      while (at < length && text[at] !== "\n") {
        if (text[at] === "\\" && text[at + 1] === "\n") {
          line += 1;
          at += 1;
        }
        at += 1;
      }
    } else if (c === "/" && text[at + 1] === "*") {
      const end = text.indexOf("*/", at + 2);
      const until = end < 0 ? length : end + 2;
      for (let i = at; i < until; i += 1) if (text[i] === "\n") line += 1;
      at = until;
    } else if (c === "#" && start && !directive) {
      directive = { kind: "directive", name: "", body: [], line };
      out.push(directive);
      at += 1;
    } else if (c <= " " || c === "\u00a0" || c === "\ufeff") at += 1;
    else {
      start = false;
      let end = at + 1;
      let kind: Token["kind"] = "sign";
      if (/[A-Za-z_$]/.test(c)) {
        kind = "name";
        while (end < length && /[\w$]/.test(text[end])) end += 1;
      } else if (/[0-9]/.test(c) || (c === "." && /[0-9]/.test(text[at + 1] ?? ""))) {
        kind = "number";
        while (end < length && (/[\w.]/.test(text[end]) || (/[+-]/.test(text[end]) && /e/i.test(text[end - 1]) && !/^0x/i.test(text.slice(at, at + 2))))) end += 1;
      } else end = at + (SIGNS.find((sign) => text.startsWith(sign, at))?.length ?? 1);
      put({ kind, text: text.slice(at, end), line, at });
      at = end;
    }
  }
  return out;
}

// Constant sums -------------------------------------------------------------------------------------------------------

const ANY: Range = [-Infinity, Infinity];
type Names = (name: string) => Range | undefined;

const hull = (...values: number[]): Range => (values.some((v) => Number.isNaN(v)) ? ANY : [Math.min(...values), Math.max(...values)]);
const both = (f: (x: number) => number) => ([a]: Range[]): Range => (a ? hull(f(a[0]), f(a[1])) : ANY);
const within = (low: number, high: number) => (): Range => [low, high];

const CALLS: Record<string, (args: Range[]) => Range> = {
  int: both(Math.trunc),
  uint: both(Math.trunc),
  float: both((x) => x),
  floor: both(Math.floor),
  ceil: both(Math.ceil),
  round: both(Math.round),
  trunc: both(Math.trunc),
  sqrt: both((x) => Math.sqrt(Math.max(0, x))),
  exp2: both((x) => 2 ** x),
  abs: ([a = ANY]) => (a[0] >= 0 ? a : a[1] <= 0 ? [-a[1], -a[0]] : [0, Math.max(-a[0], a[1])]),
  min: ([a = ANY, b = ANY]) => [Math.min(a[0], b[0]), Math.min(a[1], b[1])],
  max: ([a = ANY, b = ANY]) => [Math.max(a[0], b[0]), Math.max(a[1], b[1])],
  clamp: ([a = ANY, b = ANY, c = ANY]) => [Math.min(Math.max(a[0], b[0]), c[1]), Math.min(Math.max(a[1], b[0]), c[1])],
  mix: ([a = ANY, b = ANY, t = ANY]) => (t[0] >= 0 && t[1] <= 1 ? hull(...a, ...b) : ANY),
  mod: ([, b = ANY]) => (b[0] > 0 ? [0, b[1]] : ANY),
  fract: within(0, 1),
  step: within(0, 1),
  smoothstep: within(0, 1),
  sin: within(-1, 1),
  cos: within(-1, 1),
};

const LEVEL: Record<string, number> = { "||": 1, "^^": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6, "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10 };
const YES: Range = [1, 1];
const NO: Range = [0, 0];
const MAYBE: Range = [0, 1];
const said = (yes: boolean, no: boolean): Range => (yes ? YES : no ? NO : MAYBE);

function combine(sign: string, a: Range, b: Range): Range {
  switch (sign) {
    case "+":
      return hull(a[0] + b[0], a[1] + b[1]);
    case "-":
      return hull(a[0] - b[1], a[1] - b[0]);
    case "*":
      return hull(a[0] * b[0], a[0] * b[1], a[1] * b[0], a[1] * b[1]);
    case "/":
      return b[0] > 0 || b[1] < 0 ? hull(a[0] / b[0], a[0] / b[1], a[1] / b[0], a[1] / b[1]) : ANY;
    case "%":
      return a[0] === a[1] && b[0] === b[1] && b[0] !== 0 ? [a[0] % b[0], a[0] % b[0]] : b[0] > 0 && a[0] >= 0 ? [0, b[1]] : ANY;
    case "<<":
      return combine("*", a, hull(2 ** b[0], 2 ** b[1]));
    case ">>":
      return combine("/", a, hull(2 ** b[0], 2 ** b[1]));
    case "<":
      return said(a[1] < b[0], a[0] >= b[1]);
    case ">":
      return said(a[0] > b[1], a[1] <= b[0]);
    case "<=":
      return said(a[1] <= b[0], a[0] > b[1]);
    case ">=":
      return said(a[0] >= b[1], a[1] < b[0]);
    case "==":
      return said(a[0] === a[1] && b[0] === b[1] && a[0] === b[0], a[1] < b[0] || b[1] < a[0]);
    case "!=":
      return said(a[1] < b[0] || b[1] < a[0], a[0] === a[1] && b[0] === b[1] && a[0] === b[0]);
    case "&&":
      return said((a[0] > 0 || a[1] < 0) && (b[0] > 0 || b[1] < 0), (a[0] === 0 && a[1] === 0) || (b[0] === 0 && b[1] === 0));
    case "||":
      return said(a[0] > 0 || a[1] < 0 || b[0] > 0 || b[1] < 0, a[0] === 0 && a[1] === 0 && b[0] === 0 && b[1] === 0);
    default:
      return ANY;
  }
}

/** Between which numbers an expression lies, as far as the text says. Never throws. */
export function rangeOf(list: readonly Token[], names: Names = () => undefined): Range {
  let i = 0;
  let depth = 0;
  const atom = (): Range => {
    const token = list[i];
    if (!token || (depth += 1) > 100) return ANY;
    i += 1;
    let value: Range = ANY;
    if (token.text === "-") {
      const [a, b] = atom();
      value = [-b, -a];
    } else if (token.text === "+") value = atom();
    else if (token.text === "!") {
      const a = atom();
      value = said(a[0] === 0 && a[1] === 0, a[0] > 0 || a[1] < 0);
    } else if (token.text === "(") {
      value = level(0);
      i += 1;
    } else if (token.kind === "number") {
      const n = Number(token.text.replace(/^(0x[0-9a-f]+)u$/i, "$1").replace(/^([^x]*?)[uf]$/i, "$1"));
      value = Number.isFinite(n) ? [n, n] : ANY;
    } else if (token.kind === "name") {
      if (list[i]?.text === "(") {
        i += 1;
        const args: Range[] = [];
        while (i < list.length && list[i].text !== ")") {
          args.push(level(0));
          if (list[i]?.text !== ",") break;
          i += 1;
        }
        while (i < list.length && list[i].text !== ")") i += 1;
        i += 1;
        value = Object.hasOwn(CALLS, token.text) ? CALLS[token.text](args) : ANY;
      } else value = token.text === "true" ? YES : token.text === "false" ? NO : (names(token.text) ?? ANY);
    }
    // Parts of vectors, entries of arrays, i++: whatever they are.
    while (i < list.length && [".", "[", "++", "--"].includes(list[i].text)) {
      if (list[i].text === "[") while (i < list.length && list[i].text !== "]") i += 1;
      else if (list[i].text === ".") i += 1;
      i += 1;
      value = ANY;
    }
    depth -= 1;
    return value;
  };
  const level = (least: number): Range => {
    let left = atom();
    for (;;) {
      const sign = list[i]?.text;
      if (sign === "?" && least === 0) {
        i += 1;
        const a = level(0);
        i += 1;
        const b = level(0);
        left = left[0] > 0 ? a : left[0] === 0 && left[1] === 0 ? b : [Math.min(a[0], b[0]), Math.max(a[1], b[1])];
        continue;
      }
      const mine = sign === undefined ? undefined : LEVEL[sign];
      if (mine === undefined || mine <= least) return left;
      i += 1;
      left = combine(sign!, left, level(mine));
    }
  };
  if (!list.length) return ANY;
  const value = level(0);
  return i === list.length ? value : ANY;
}

// Macros --------------------------------------------------------------------------------------------------------------

interface Macro {
  params: string[] | null;
  body: Token[];
}

/** What stops the reading: thrown inside, always caught by `checkShader`. */
class Stop extends Error {
  constructor(readonly issue: ShaderIssue) {
    super(issue.message);
  }
}
const tooLong = (line: number) => new Stop({ line, code: "size", message: "This shader becomes far too long when its macros and functions are written out." });

class Preprocessor {
  readonly out: Token[] = [];
  private readonly macros = new Map<string, Macro>();
  private readonly asides: { on: boolean; done: boolean; sure: boolean }[] = [];
  /**
   * Every word written while macros are written out, in arguments and bodies on the way too: a macro can throw away
   * what it was given, so the length of what comes out says nothing about the work it took.
   */
  private work = 0;

  constructor(
    defines: Readonly<Record<string, string | number>>,
    private readonly issues: ShaderIssue[],
  ) {
    for (const [name, value] of Object.entries({ GL_ES: 1, __VERSION__: 300, ...defines })) this.macros.set(name, { params: null, body: tokenize(String(value)) as Token[] });
  }

  run(entries: readonly (Token | Directive)[]): Token[] {
    let run: Token[] = [];
    const flush = () => {
      this.expand(run, new Set(), this.out);
      run = [];
    };
    for (const entry of entries) {
      if (entry.kind === "directive") {
        flush();
        this.directive(entry);
      } else if (this.asides.every((a) => a.on)) run.push(entry);
    }
    flush();
    return this.out;
  }

  private directive({ name, body, line }: Directive): void {
    const { asides, macros } = this;
    if (name === "if" || name === "ifdef" || name === "ifndef") {
      const value = name === "if" ? this.decide(body) : macros.has(body[0]?.text ?? "") === (name === "ifdef") ? YES : NO;
      const no = value[0] === 0 && value[1] === 0;
      asides.push({ on: !no, done: !no, sure: value[0] === value[1] });
      return;
    }
    const top = asides.at(-1);
    if (name === "elif" && top) {
      const value = this.decide(body);
      const no = value[0] === 0 && value[1] === 0;
      top.on = !no && (!top.done || !top.sure);
      if (top.on) Object.assign(top, { done: true, sure: value[0] === value[1] });
      return;
    }
    if (name === "else" && top) {
      // Where nobody can tell, both parts count.
      top.on = !top.done || !top.sure;
      return;
    }
    if (name === "endif") return void asides.pop();
    if (!asides.every((a) => a.on)) return;
    if (name === "undef") macros.delete(body[0]?.text ?? "");
    else if (name === "define" && body[0]?.kind === "name") {
      const [word, open] = body;
      // A bracket right behind the name makes it a macro with parameters.
      if (open?.text === "(" && open.at === word.at + word.text.length) {
        const close = body.findIndex((t) => t.text === ")");
        macros.set(word.text, { params: body.slice(2, Math.max(2, close)).flatMap((t) => (t.kind === "name" ? t.text : [])), body: close < 0 ? [] : body.slice(close + 1) });
      } else macros.set(word.text, { params: null, body: body.slice(1) });
    } else if (["version", "extension", "include", "line"].includes(name)) {
      const why = name === "version" ? "Sonara writes the beginning of the shader itself" : name === "include" ? "a shader can’t load other files" : name === "extension" ? "extensions aren’t the same on every device" : "it would move the line numbers";
      this.issues.push({ line, code: "directive", message: `Leave out “#${name}”: ${why}.` });
    }
  }

  private decide(body: readonly Token[]): Range {
    const flat: Token[] = [];
    for (let i = 0; i < body.length; i += 1) {
      const token = body[i];
      if (token.text !== "defined") {
        flat.push(token);
        continue;
      }
      const bracket = body[i + 1]?.text === "(";
      const name = body[i + (bracket ? 2 : 1)]?.text ?? "";
      flat.push({ ...token, kind: "number", text: this.macros.has(name) ? "1" : "0" });
      i += bracket ? 3 : 1;
    }
    const out: Token[] = [];
    this.expand(flat, new Set(), out);
    return rangeOf(out, () => NO);
  }

  /** Counts `n` more written words. */
  private write(n: number, line: number): void {
    this.work += n;
    if (this.work > SHADER_LIMITS.written_out) throw tooLong(line);
  }

  private expand(list: readonly Token[], hidden: ReadonlySet<string>, out: Token[]): void {
    if (hidden.size > 60) throw tooLong(list[0]?.line ?? 1);
    for (let i = 0; i < list.length; i += 1) {
      const token = list[i];
      const macro = token.kind === "name" && !hidden.has(token.text) ? this.macros.get(token.text) : undefined;
      if (!macro || (macro.params && list[i + 1]?.text !== "(")) {
        out.push(token);
        this.write(1, token.line);
        if (out.length > SHADER_LIMITS.tokens) throw tooLong(token.line);
        continue;
      }
      // Each argument is written out first, used or not, as drivers do (ANGLE among them): all of that is work.
      const args: Token[][] = [];
      if (macro.params) {
        let depth = 0;
        let from = i + 2;
        for (i += 1; i < list.length; i += 1) {
          const { text } = list[i];
          if (text === "(" || text === "[") depth += 1;
          else if (text === ")" || text === "]") depth -= 1;
          if (depth === 0 || (depth === 1 && text === ",")) {
            const arg: Token[] = [];
            this.expand(list.slice(from, i), hidden, arg);
            args.push(arg);
            from = i + 1;
            if (depth === 0) break;
          }
        }
      }
      const body: Token[] = [];
      for (const part of macro.body) {
        const at = part.kind === "name" && macro.params ? macro.params.indexOf(part.text) : -1;
        if (at < 0) {
          body.push({ ...part, line: token.line, at: -1 });
          this.write(1, token.line);
        } else {
          const arg = args[at] ?? [];
          for (const word of arg) body.push(word);
          this.write(arg.length, token.line);
        }
        if (body.length > SHADER_LIMITS.tokens) throw tooLong(token.line);
      }
      this.expand(body, new Set(hidden).add(token.text), out);
    }
  }
}

// Functions and loops -------------------------------------------------------------------------------------------------

const TYPE = /^(?:float|int|uint|bool|[iub]?vec[234]|mat[234](?:x[234])?)$/;
const SCALAR = /^(?:float|int|uint)$/;
const ASSIGN = new Set(["=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^="]);
const READS = /^(?:texture(?:Lod|Grad|Proj|Offset|LodOffset|ProjLod)?|texelFetch(?:Offset)?|texture2D(?:Lod|Proj|LodEXT|GradEXT)?|textureCube)$/;
const HEAVY = /^(?:pow|exp2?|log2?|sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|inverse|determinant)$/;

interface Func {
  name: string;
  line: number;
  params: { name: string; type: string; out: boolean }[];
  /** Index of the opening and the closing bracket. */
  open: number;
  close: number;
  /** Numbers it changes after giving them their first value: outside of loop headers, and anywhere. */
  changed: Set<string>;
  moved: Set<string>;
}

interface Scope {
  values: Map<string, Range>;
  /** First values of variables that loops count with. */
  starts: Map<string, Range>;
  up: Scope | null;
}

const inside = (up: Scope | null): Scope => ({ values: new Map(), starts: new Map(), up });
function find(scope: Scope | null, name: string, where: "values" | "starts"): Range | undefined {
  for (let s = scope; s; s = s.up) {
    const value = s[where].get(name);
    if (value) return value;
  }
  return undefined;
}

const NOTHING = (): ShaderCost => ({ rounds: 0, reads: 0, work: 0, size: 0 });
function add(to: ShaderCost, more: Readonly<ShaderCost>, times = 1): void {
  to.rounds += more.rounds * times;
  to.reads += more.reads * times;
  to.work += more.work * times;
  to.size += more.size;
}

class Reader {
  readonly functions = new Map<string, Func[]>();
  readonly insertions: { at: number; text: string }[] = [];
  readonly guarded: number[] = [];
  private readonly pair: Int32Array;
  private readonly globals = inside(null);
  /** Places where a variable is declared, not changed. */
  private readonly declared = new Set<number>();
  private readonly known = new Map<string, ShaderCost>();
  private readonly running = new Set<Func>();
  private readonly counted = new Map<number, string>();
  private visits = 0;

  constructor(
    private readonly list: readonly Token[],
    private readonly options: ShaderCheckOptions,
    private readonly issues: ShaderIssue[],
  ) {
    this.pair = this.match();
    for (const [name, range] of Object.entries(options.ranges ?? {})) this.globals.values.set(name, range);
    this.declarations();
    this.outline();
  }

  private say(line: number, code: ShaderIssueCode, message: string): void {
    if (!this.issues.some((i) => i.line === line && i.code === code)) this.issues.push({ line, code, message });
  }

  private match(): Int32Array {
    const pair = new Int32Array(this.list.length).fill(-1);
    const open: number[] = [];
    this.list.forEach(({ text, line }, i) => {
      if (text === "(" || text === "[" || text === "{") open.push(i);
      else if (text === ")" || text === "]" || text === "}") {
        const from = open.pop();
        if (from === undefined) throw new Stop({ line, code: "brackets", message: `This “${text}” has no beginning.` });
        // What was opened last is what's missing its end: that's the line to look at, not the one where it shows.
        if (!["()", "[]", "{}"].includes(this.list[from].text + text)) throw this.unclosed(from);
        pair[from] = i;
        pair[i] = from;
      }
    });
    const left = open.pop();
    if (left !== undefined) throw this.unclosed(left);
    return pair;
  }

  private unclosed(i: number): Stop {
    return new Stop({ line: this.list[i].line, code: "brackets", message: `This “${this.list[i].text}” is never closed.` });
  }

  /** Marks `float a = 1.0, b;`: these give a first value. */
  private declarations(): void {
    const { list, declared } = this;
    for (let i = 0; i < list.length - 1; i += 1) {
      if (!TYPE.test(list[i].text) || list[i + 1].kind !== "name") continue;
      let at = i + 1;
      for (;;) {
        declared.add(at);
        while (at < list.length && ![",", ";", ")", "{"].includes(list[at].text)) at = this.over(at);
        if (list[at]?.text !== "," || list[at + 1]?.kind !== "name" || TYPE.test(list[at + 1].text)) break;
        at += 1;
      }
    }
  }

  /** The next place, not looking into brackets. */
  private over(i: number): number {
    const text = this.list[i]?.text;
    return (text === "(" || text === "[" || text === "{" ? this.pair[i] : i) + 1;
  }

  private outline(): void {
    const { list, functions } = this;
    const bodies: [number, number][] = [];
    for (let i = 0; i < list.length; i = this.over(i)) {
      if (list[i].text !== "{" || list[i - 1]?.text !== ")") continue;
      const from = this.pair[i - 1];
      const name = list[from - 1];
      if (name?.kind !== "name") continue;
      const params = this.split(from + 1, i - 1).map((words) => {
        const plain = words.filter((w) => w.kind === "name");
        const at = plain.findIndex((w) => TYPE.test(w.text));
        return { type: plain[at]?.text ?? "", name: plain[at + 1]?.text ?? "", out: plain.some((w) => w.text === "out" || w.text === "inout") };
      });
      const func: Func = { name: name.text, line: name.line, params, open: i, close: this.pair[i], changed: new Set(), moved: new Set() };
      this.changes(func);
      functions.set(func.name, [...(functions.get(func.name) ?? []), func]);
      bodies.push([func.open, func.close]);
    }
    // Numbers with a name, for the whole text, unless a function changes them.
    const changed = new Set([...functions.values()].flat().flatMap((f) => [...f.moved]));
    for (const at of [...this.declared].sort((a, b) => a - b)) {
      if (bodies.some(([a, b]) => at > a && at < b)) continue;
      this.measureArray(at, this.globals);
      if (list[at + 1]?.text !== "=" || changed.has(list[at].text)) continue;
      this.globals.values.set(list[at].text, this.sum(at + 2, this.endOfValue(at + 2), this.globals));
    }
  }

  private changes(func: Func): void {
    const { list, declared } = this;
    let header = -1;
    for (let i = func.open; i < func.close; i += 1) {
      const token = list[i];
      if (token.text === "for" && list[i + 1]?.text === "(") header = Math.max(header, this.pair[i + 1]);
      if (token.kind !== "name" || declared.has(i) || list[i - 1]?.text === ".") continue;
      const next = list[i + 1]?.text ?? "";
      const steps = next === "++" || next === "--" || list[i - 1]?.text === "++" || list[i - 1]?.text === "--";
      if (!steps && !ASSIGN.has(next) && !this.handedOut(i)) continue;
      func.moved.add(token.text);
      if (i > header) func.changed.add(token.text);
    }
  }

  /** `f(i)` where the function writes to that parameter. */
  private handedOut(i: number): boolean {
    const before = this.list[i - 1]?.text;
    const after = this.list[i + 1]?.text;
    if ((before !== "(" && before !== ",") || (after !== ")" && after !== ",")) return false;
    let open = i - 1;
    while (open > 0 && this.list[open].text !== "(") open = this.list[open].text === ")" || this.list[open].text === "]" ? this.pair[open] - 1 : open - 1;
    return this.functions.get(this.list[open - 1]?.text ?? "")?.some((f) => f.params.some((p) => p.out)) ?? false;
  }

  /** The words between two places, cut at commas that aren't in brackets. */
  private split(from: number, to: number, at = ","): Token[][] {
    const out: Token[][] = [];
    let start = from;
    for (let i = from; i < to; i = this.over(i)) {
      if (this.list[i].text !== at) continue;
      out.push(this.list.slice(start, i));
      start = i + 1;
    }
    if (start < to || out.length) out.push(this.list.slice(start, to));
    return out;
  }

  private endOfValue(i: number): number {
    let at = i;
    while (at < this.list.length && ![",", ";", ")"].includes(this.list[at].text)) at = this.over(at);
    return at;
  }

  private sum(from: number, to: number, scope: Scope): Range {
    return rangeOf(this.list.slice(from, to), (name) => find(scope, name, "values"));
  }

  private measureArray(at: number, scope: Scope): void {
    const { list } = this;
    // float a[8] and float[8] a
    const open = list[at + 1]?.text === "[" ? at + 1 : list[at - 1]?.text === "]" ? this.pair[at - 1] : -1;
    if (open < 0) return;
    const [, most] = this.sum(open + 1, this.pair[open], scope);
    if (Number.isFinite(most) && most > SHADER_LIMITS.array) this.say(list[at].line, "array", `This list has ${most} entries; ${SHADER_LIMITS.array} are possible.`);
  }

  // What it costs ------------------------------------------------------------------------------------------------------

  private visit(line: number): void {
    this.visits += 1;
    if (this.visits > 400_000) throw tooLong(line);
  }

  /** The cost of a call, with what is known about its arguments. */
  call(name: string, args: readonly Range[], line: number): ShaderCost {
    const found = this.functions.get(name);
    if (!found) {
      const given = this.options.known?.[name];
      if (given) return { ...NOTHING(), size: 1, ...given };
      return READS.test(name) ? { rounds: 0, reads: 1, work: 8, size: 1 } : { rounds: 0, reads: 0, work: HEAVY.test(name) ? 6 : 2, size: 1 };
    }
    const most = NOTHING();
    // Which of several with the same name is meant depends on types, which aren't followed here: not one that is running.
    const others = found.filter((f) => !this.running.has(f));
    for (const func of others.length ? others : found) {
      if (args.length !== func.params.length && found.length > 1 && others.some((f) => f.params.length === args.length)) continue;
      const cost = this.body(func, args, line);
      if (cost.work >= most.work) Object.assign(most, cost);
    }
    return most;
  }

  private body(func: Func, args: readonly Range[], line: number): ShaderCost {
    const scope = inside(this.globals);
    func.params.forEach((p, i) => {
      if (p.name) scope.values.set(p.name, !p.out && SCALAR.test(p.type) && !func.moved.has(p.name) ? (args[i] ?? ANY) : ANY);
    });
    const key = `${func.open}:${JSON.stringify([...scope.values.values()].map(([a, b]) => [String(a), String(b)]))}`;
    const known = this.known.get(key);
    if (known) return known;
    if (this.running.has(func)) {
      this.say(line, "recursion", `“${func.name}” calls itself; a shader can’t do that.`);
      return NOTHING();
    }
    this.running.add(func);
    const cost = this.block(func.open + 1, func.close, scope, func);
    this.running.delete(func);
    this.known.set(key, cost);
    return cost;
  }

  private block(from: number, to: number, up: Scope, func: Func): ShaderCost {
    const cost = NOTHING();
    const scope = inside(up);
    for (let i = from; i < to; ) i = this.statement(i, to, scope, func, cost);
    if (cost.size > SHADER_LIMITS.written_out) throw tooLong(this.list[from]?.line ?? 1);
    return cost;
  }

  /** The place after the statement that begins at `i`. */
  private after(i: number): number {
    const { list, pair } = this;
    const text = list[i]?.text;
    if (text === undefined) return i + 1;
    if (text === "{") return pair[i] + 1;
    if ((text === "for" || text === "while" || text === "if" || text === "switch") && list[i + 1]?.text === "(") {
      const end = this.after(pair[i + 1] + 1);
      return text === "if" && list[end]?.text === "else" ? this.after(end + 1) : end;
    }
    if (text === "do" || text === "else") {
      const end = this.after(i + 1);
      return text === "do" && list[end]?.text === "while" ? pair[end + 1] + 2 : end;
    }
    let at = i;
    while (at < list.length && list[at].text !== ";") {
      if (list[at].text === "}") return at;
      at = this.over(at);
    }
    return at + 1;
  }

  private statement(i: number, to: number, scope: Scope, func: Func, cost: ShaderCost): number {
    const { list, pair } = this;
    const token = list[i];
    this.visit(token.line);
    if (token.text === "{") {
      add(cost, this.block(i + 1, pair[i], scope, func));
      return pair[i] + 1;
    }
    const bracket = list[i + 1]?.text === "(";
    if (token.text === "if" && bracket) {
      this.expression(i + 2, pair[i + 1], scope, cost);
      const then = pair[i + 1] + 1;
      const end = this.after(then);
      // "if (PASSINDEX == 0)" with a fixed number: what never runs costs nothing.
      const [least, most] = this.sum(i + 2, pair[i + 1], scope);
      const never = least === 0 && most === 0;
      const always = least > 0 || most < 0;
      const a = never ? NOTHING() : this.block(then, Math.min(end, to), scope, func);
      if (list[end]?.text !== "else") {
        add(cost, a);
        return end;
      }
      const last = this.after(end + 1);
      const b = always ? NOTHING() : this.block(end + 1, Math.min(last, to), scope, func);
      const size = a.size + b.size;
      add(cost, a.work >= b.work ? { ...a, size } : { ...b, size });
      return last;
    }
    if (token.text === "for" && bracket) return this.loop(i, to, scope, func, cost);
    if ((token.text === "while" && bracket) || token.text === "do") return this.endless(i, to, scope, func, cost);
    if (token.text === "switch" && bracket) {
      this.expression(i + 2, pair[i + 1], scope, cost);
      return pair[i + 1] + 1;
    }
    const end = Math.min(this.after(i), to);
    this.expression(i, end, scope, cost);
    for (let at = i; at < end; at += 1) if (this.declared.has(at)) this.declare(at, scope, func);
    return Math.max(end, i + 1);
  }

  private declare(at: number, scope: Scope, func: Func): void {
    const { list } = this;
    const name = list[at].text;
    this.measureArray(at, scope);
    const value = list[at + 1]?.text === "=" ? this.sum(at + 2, this.endOfValue(at + 2), scope) : ([0, 0] as const);
    scope.values.set(name, func.moved.has(name) || list[at + 1]?.text !== "=" ? ANY : value);
    if (!func.changed.has(name)) scope.starts.set(name, value);
  }

  private expression(from: number, to: number, scope: Scope, cost: ShaderCost): void {
    const { list, pair } = this;
    for (let i = from; i < to; i += 1) {
      const token = list[i];
      this.visit(token.line);
      if (token.kind === "sign") {
        if ("+-*/%".includes(token.text[0]) && token.text !== "++") cost.work += 1;
        cost.size += 1;
      } else if (token.kind === "name" && list[i + 1]?.text === "(") {
        const args = this.functions.has(token.text) ? this.split(i + 2, pair[i + 1]).map((words) => rangeOf(words, (name) => find(scope, name, "values"))) : [];
        add(cost, this.call(token.text, args, token.line));
      }
    }
  }

  private loop(i: number, to: number, up: Scope, func: Func, cost: ShaderCost): number {
    const { list, pair } = this;
    const { line } = list[i];
    const close = pair[i + 1];
    const parts: [number, number][] = [];
    let start = i + 2;
    for (let at = start; at <= close; at = this.over(at)) {
      if (list[at].text !== ";" && at !== close) continue;
      parts.push([start, at]);
      start = at + 1;
    }
    const end = this.after(close + 1);
    // Not a loop header; the driver says what is wrong with it.
    if (parts.length !== 3) return end;
    const [first, test, step] = parts;
    const scope = inside(up);
    this.expression(first[0], first[1], scope, cost);
    for (let at = first[0]; at < first[1]; at += 1) {
      if (this.declared.has(at)) this.declare(at, scope, func);
      if (this.declared.has(at) || (list[at].kind === "name" && list[at + 1]?.text === "=")) scope.starts.set(list[at].text, list[at + 1]?.text === "=" ? this.sum(at + 2, this.endOfValue(at + 2), scope) : [0, 0]);
    }
    const one = NOTHING();
    this.expression(test[0], test[1], scope, one);
    this.expression(step[0], step[1], scope, one);
    one.work += 1;
    const rounds = this.rounds(test, step, [close + 1, end], scope);
    for (const [name] of this.steps(step[0], step[1], scope)) scope.values.set(name, this.reach(name, test, scope));
    add(one, this.block(close + 1, Math.min(end, to), scope, func));
    one.rounds += 1;
    if (rounds === null) this.unbounded(i, end, line, one, cost, test);
    else add(cost, one, Math.max(1, rounds));
    return end;
  }

  /** What the counter can be inside the loop. */
  private reach(name: string, test: [number, number], scope: Scope): Range {
    const start = find(scope, name, "starts") ?? ANY;
    const limits = this.bounds(name, test, scope);
    let [least, most] = start;
    for (const { sign, value } of limits) {
      if (sign.startsWith("<")) most = Math.max(most, value[1]);
      else least = Math.min(least, value[0]);
    }
    return limits.length ? [least, most] : ANY;
  }

  /** The parts of a condition that compare the counter with something. All of them hold at the same time. */
  private bounds(name: string, [from, to]: [number, number], scope: Scope): { sign: string; value: Range }[] {
    const out: { sign: string; value: Range }[] = [];
    let words = this.list.slice(from, to);
    while (words[0]?.text === "(" && this.pair[from] === to - 1) {
      from += 1;
      to -= 1;
      words = this.list.slice(from, to);
    }
    for (let i = from; i < to; i = this.over(i)) if (this.list[i].text === "||" || this.list[i].text === "?") return out;
    const parts: [number, number][] = [];
    let start = from;
    for (let i = from; i <= to; i = i < to ? this.over(i) : i + 1) {
      if (i !== to && this.list[i].text !== "&&") continue;
      parts.push([start, i]);
      start = i + 1;
    }
    for (const [a, b] of parts) {
      if (this.list[a]?.text === "(" && this.pair[a] === b - 1) {
        out.push(...this.bounds(name, [a + 1, b - 1], scope));
        continue;
      }
      let at = a;
      while (at < b && !["<", ">", "<=", ">=", "!="].includes(this.list[at].text)) at = this.over(at);
      if (at >= b) continue;
      const sign = this.list[at].text;
      const counts = (words: Token[]) => words.filter((w) => w.text !== "++" && w.text !== "--");
      const left = counts(this.list.slice(a, at));
      const right = counts(this.list.slice(at + 1, b));
      const names: Names = (n) => find(scope, n, "values");
      if (left.length === 1 && left[0].text === name) out.push({ sign, value: rangeOf(right, names) });
      else if (right.length === 1 && right[0].text === name) out.push({ sign: { "<": ">", ">": "<", "<=": ">=", ">=": "<=", "!=": "!=" }[sign]!, value: rangeOf(left, names) });
    }
    return out;
  }

  /** What a header or a body does to its numbers: added to, or multiplied by. */
  private steps(from: number, to: number, scope: Scope): [name: string, how: "add" | "times" | "other", by: Range][] {
    const { list } = this;
    const out: [string, "add" | "times" | "other", Range][] = [];
    for (let i = from; i < to; i += 1) {
      const token = list[i];
      if (token.kind !== "name" || list[i - 1]?.text === ".") continue;
      const before = i > from ? list[i - 1].text : "";
      const next = i + 1 < to ? list[i + 1].text : "";
      if (next === "++" || before === "++") out.push([token.text, "add", YES]);
      else if (next === "--" || before === "--") out.push([token.text, "add", [-1, -1]]);
      else if (this.declared.has(i) && next === "=") out.push([token.text, "other", ANY]);
      else if (ASSIGN.has(next)) {
        const end = Math.min(this.endOfValue(i + 2), to);
        const value = () => this.sum(i + 2, end, scope);
        const [own, sign] = [list[i + 2]?.text, list[i + 3]?.text ?? ""];
        if (next === "+=") out.push([token.text, "add", value()]);
        else if (next === "-=") out.push([token.text, "add", combine("-", NO, value())]);
        else if (next === "*=") out.push([token.text, "times", value()]);
        else if (next === "/=") out.push([token.text, "times", combine("/", YES, value())]);
        else if (next === "<<=") out.push([token.text, "times", combine("<<", YES, value())]);
        else if (next === ">>=") out.push([token.text, "times", combine(">>", YES, value())]);
        else if (next === "=" && own === token.text && "+-*/".includes(sign) && sign && this.plainTail(i + 4, end)) {
          const by = this.sum(i + 4, end, scope);
          out.push([token.text, sign === "+" || sign === "-" ? "add" : "times", sign === "+" || sign === "*" ? by : combine(sign, sign === "-" ? NO : YES, by)]);
        } else out.push([token.text, "other", ANY]);
      } else if (this.handedOut(i)) out.push([token.text, "other", ANY]);
    }
    return out;
  }

  /** `i = i + a * b` is a step of a · b; `i = i * 2 + 1` isn't one of 2 + 1. */
  private plainTail(from: number, to: number): boolean {
    for (let i = from; i < to; i = this.over(i)) if (i > from && ["+", "-", "?", "<", ">"].includes(this.list[i].text)) return false;
    return true;
  }

  /** How often it runs at most, or null when the text doesn't say. */
  private rounds(test: [number, number], step: [number, number], body: [number, number], scope: Scope): number | null {
    let least: number | null = null;
    for (const [name, how, by] of [...this.steps(step[0], step[1], scope), ...this.steps(test[0], test[1], scope)]) {
      if (how === "other") continue;
      const start = find(scope, name, "starts");
      if (!start || !this.keeps(name, body, how, by, scope)) continue;
      for (const { sign, value } of this.bounds(name, test, scope)) {
        const n = roundsOf(start, sign, value, how, by);
        if (n !== null && (least === null || n < least)) least = n;
      }
    }
    return least;
  }

  /** The body doesn't turn the counter back. */
  private keeps(name: string, [from, to]: [number, number], how: "add" | "times", by: Range, scope: Scope): boolean {
    for (let i = from; i < to; i += 1) {
      if (this.list[i].text !== name) continue;
      if (this.declared.has(i)) {
        // Another variable of the same name, until the end of its block or loop.
        let depth = 0;
        while (i < to && depth >= 0) {
          const { text } = this.list[i];
          depth += text === "{" || text === "(" ? 1 : text === "}" || text === ")" ? -1 : 0;
          i += 1;
        }
        // It was in the header of a loop: that loop's body is its own, too.
        if (this.list[i - 1]?.text === ")") i = this.after(i);
        i -= 1;
        continue;
      }
      for (const [changed, way, more] of this.steps(i, Math.min(to, this.endOfValue(i) + 1), scope)) {
        if (changed !== name) continue;
        const same = way === how && (how === "add" ? (by[0] > 0 ? more[0] >= 0 : more[1] <= 0) : by[0] > 1 ? more[0] >= 1 : more[1] <= 1 && more[0] > 0);
        if (!same) return false;
        break;
      }
    }
    return true;
  }

  private endless(i: number, to: number, scope: Scope, func: Func, cost: ShaderCost): number {
    const { list, pair } = this;
    const end = this.after(i);
    const one = NOTHING();
    one.rounds = 1;
    const isDo = list[i].text === "do";
    const from = isDo ? i + 1 : pair[i + 1] + 1;
    const last = isDo ? this.after(i + 1) : end;
    add(one, this.block(from, Math.min(last, to), scope, func));
    const open = isDo ? last + 1 : i + 1;
    if (list[open]?.text === "(") {
      this.expression(open + 1, pair[open], scope, one);
      this.unbounded(i, end, list[i].line, one, cost, [open + 1, pair[open]]);
    }
    return end;
  }

  /** A loop nobody can count: refused, or given a limit. */
  private unbounded(i: number, end: number, line: number, one: ShaderCost, cost: ShaderCost, test: [number, number]): void {
    const { list, options } = this;
    const guard = options.guard ?? 0;
    const last = list[end - 1];
    const stop = list[test[1]];
    if (guard > 0 && list[i].at >= 0 && last && last.at >= 0 && stop.at >= 0 && (test[0] === test[1] || list[test[0]].at >= 0)) {
      add(cost, one, guard);
      if (this.counted.has(i)) return;
      const name = `sonaraRounds${this.counted.size}`;
      this.counted.set(i, name);
      this.guarded.push(line);
      this.insertions.push({ at: list[i].at, text: `{${name}=0;` }, { at: last.at + last.text.length, text: "}" });
      if (test[0] === test[1]) this.insertions.push({ at: stop.at, text: `${name}++<${guard}` });
      else this.insertions.push({ at: list[test[0]].at, text: "(" }, { at: stop.at, text: `)&&${name}++<${guard}` });
      return;
    }
    add(cost, one);
    const word = list[i].text;
    this.say(line, "endless", word === "for" ? "Nobody can tell when this loop ends. Give it a fixed number of rounds: for (int i = 0; i < 64; i++)." : `“${word}” can run forever. Use a loop with a fixed number of rounds: for (int i = 0; i < 64; i++).`);
  }

  get counters(): string {
    return this.counted.size ? `int ${[...this.counted.values()].join(",")};` : "";
  }
}

function roundsOf(start: Range, sign: string, limit: Range, how: "add" | "times", by: Range): number | null {
  let n: number;
  if (sign === "!=") {
    // Only when it lands on it exactly.
    if (how !== "add" || start[0] !== start[1] || limit[0] !== limit[1] || by[0] !== by[1] || by[0] === 0) return null;
    n = (limit[0] - start[0]) / by[0];
    return Number.isInteger(n) && n >= 0 ? n : null;
  }
  const upwards = sign.startsWith("<");
  if (how === "add") {
    if (upwards ? !(by[0] > 0) : !(by[1] < 0)) return null;
    n = upwards ? (limit[1] - start[0]) / by[0] : (start[1] - limit[0]) / -by[1];
  } else {
    if (upwards ? !(by[0] > 1 && start[0] > 0) : !(by[1] < 1 && by[0] >= 0 && limit[0] > 0)) return null;
    n = upwards ? Math.log(limit[1] / start[0]) / Math.log(by[0]) : by[1] === 0 ? 1 : Math.log(start[1] / limit[0]) / -Math.log(by[1]);
  }
  if (!Number.isFinite(n)) return n === -Infinity ? 0 : null;
  const rounded = Math.ceil(n - 1e-9);
  return Math.max(0, sign.endsWith("=") && rounded - n < 1e-9 ? rounded + 1 : rounded);
}

const thousands = (n: number) => (Number.isFinite(n) ? Math.round(n).toLocaleString("en-US") : "endless");

/** Reads a shader. Never throws. */
export function checkShader(text: string, options: ShaderCheckOptions = {}): ShaderReport {
  const issues: ShaderIssue[] = [];
  const report: ShaderReport = { issues, cost: NOTHING(), names: new Set(), functions: new Set(), text, counters: "", guarded: [] };
  if (byteLength(text) > LIMITS.code_bytes) {
    issues.push({ line: 1, code: "length", message: `The code is longer than ${LIMITS.code_bytes / 1024} KB.` });
    return report;
  }
  try {
    const list = new Preprocessor(options.defines ?? {}, issues).run(tokenize(text));
    report.names = new Set(list.filter((t) => t.kind === "name").map((t) => t.text));
    const reader = new Reader(list, options, issues);
    report.functions = new Set(reader.functions.keys());
    const entries = (options.entry ?? ["main", "mainImage", "draw"]).filter((name) => reader.functions.has(name)).slice(0, options.entry ? undefined : 1);
    for (const name of entries.length ? entries : reader.functions.keys()) add(report.cost, reader.call(name, [], 1));
    const { rounds, reads } = report.cost;
    const line = reader.functions.get(entries[0] ?? "")?.[0].line ?? 1;
    if (rounds > SHADER_LIMITS.rounds) issues.push({ line, code: "rounds", message: `Its loops run ${thousands(rounds)} rounds for every pixel; ${thousands(SHADER_LIMITS.rounds)} are possible.` });
    if (reads > SHADER_LIMITS.reads) issues.push({ line, code: "reads", message: `It reads pictures ${thousands(reads)} times for every pixel; ${thousands(SHADER_LIMITS.reads)} are possible.` });
    if (reader.insertions.length) {
      report.guarded = [...new Set(reader.guarded)].sort((a, b) => a - b);
      report.text = insert(text, reader.insertions);
      report.counters = reader.counters;
    }
  } catch (error) {
    if (error instanceof Stop) issues.push(error.issue);
    // Nested deeper than JavaScript can follow: no shader anybody wrote.
    else issues.push(tooLong(1).issue);
  }
  issues.sort((a, b) => a.line - b.line);
  return report;
}

/** Puts pieces into a text at places of the original. No line moves. */
function insert(text: string, pieces: { at: number; text: string }[]): string {
  // Where one loop ends and the next begins, the end comes first.
  const sorted = [...pieces].sort((a, b) => a.at - b.at || Number(a.text !== "}") - Number(b.text !== "}"));
  let out = "";
  let from = 0;
  for (const piece of sorted) {
    out += text.slice(from, piece.at) + piece.text;
    from = piece.at;
  }
  return out + text.slice(from);
}
