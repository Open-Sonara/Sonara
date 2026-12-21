/**
 * MilkDrop shaders (HLSL, or the GLSL of converted packs) → GLSL ES 3.00 that this app wrote itself: only what the tree
 * says is put into words again, with every type known. HLSL converts between types silently (a float3 becomes a float2 by
 * losing its end, a number becomes a color), GLSL refuses all of that, so each value carries its type along.
 *
 * Matrices: HLSL's rows are kept as GLSL's columns. Then constructors, `m[i]` and `_m01` mean the same in both, and
 * `mul(v, m)` is `m * v`.
 *
 * Nets for shaders of strangers: one counter for the rounds of all loops, a limit for the size with every function
 * written out, no recursion, and values that would be "not a number" are avoided where drivers differ.
 */
import { INPUTS, isFile, OWN, textureOf, type TextureUse } from "./known";
import { type Declared, type Dialect, type Expr, FLOAT, type Func, type NumType, parseShader, type ShaderTree, type Stmt, type Type } from "./syntax";
import { ShaderTextError } from "./tokens";

export interface TranslateOptions {
  dialect: Dialect;
  kind: "warp" | "comp";
}
export interface TranslatedShader {
  /** A fragment shader without its first lines (version, precision). It ends with `finish(color)`, which the caller defines. */
  glsl: string;
  textures: TextureUse[];
  /** Textures whose size it asks for: `uSizes[i]`. */
  sizes: string[];
  rotations: boolean;
  /** Names of picture files it wants. */
  files: string[];
}

/** Rounds of all loops of one pixel together. */
export const MOST_ROUNDS = 1024;
/** Parts of the shader with every function put in the place of its calls. */
const MOST_PARTS = 80_000;
/** Of WebGL's 16 at least, some are taken. */
export const MOST_TEXTURES = 11;
const MOST_ARRAY = 1024;

interface Value {
  c: string;
  t: Type;
  /** A number written in the shader. */
  lit?: number;
}
interface Variable {
  code: string;
  type: Type;
  lit?: number;
  /** Not to be written. */
  fixed?: boolean;
}
interface Known {
  func: Func;
  code: string;
  size: number;
  /** Functions it calls, and how often. */
  calls: Map<Known, number>;
}

const BOOL: NumType = { k: "num", s: "bool", n: 1, rows: 0 };
const INT: NumType = { k: "num", s: "int", n: 1, rows: 0 };
const vec = (n: number): NumType => ({ ...FLOAT, n });
const isNum = (t: Type): t is NumType => t.k === "num";

export function glslType(t: Type): string {
  switch (t.k) {
    case "void":
      return "void";
    case "sampler":
      return `highp sampler${t.dim}D`;
    case "array":
      return `${glslType(t.of)}[${t.size}]`;
  }
  if (t.rows) return `mat${t.rows}x${t.n}`;
  return t.n === 1 ? t.s : `${t.s === "float" ? "" : t.s[0]}vec${t.n}`;
}

const floatText = (v: number): string => {
  const s = String(Math.max(-3e38, Math.min(3e38, v)));
  return /[.e]/.test(s) ? s : `${s}.0`;
};
/** For messages. */
const nameOf = (t: Type): string => (isNum(t) ? (t.rows ? `float${t.rows}x${t.n}` : `${t.s}${t.n > 1 ? t.n : ""}`) : t.k);

/** One value in, the same type out; written per component. `$` is the value. */
const SIMPLE: Record<string, string> = {
  abs: "abs($)",
  acos: "acos(clamp($, -1.0, 1.0))",
  asin: "asin(clamp($, -1.0, 1.0))",
  ceil: "ceil($)",
  cos: "cos($)",
  cosh: "cosh(clamp($, -80.0, 80.0))",
  degrees: "degrees($)",
  exp: "exp($)",
  exp2: "exp2($)",
  floor: "floor($)",
  frac: "fract($)",
  fract: "fract($)",
  fwidth: "fwidth($)",
  inversesqrt: "sRoot($)",
  log: "sLog($)",
  log10: "(sLog($) * 0.4342944819)",
  log2: "(sLog($) * 1.4426950409)",
  normalize: "sUnit($)",
  radians: "radians($)",
  round: "floor($ + 0.5)",
  rsqrt: "sRoot($)",
  saturate: "clamp($, 0.0, 1.0)",
  sign: "sign($)",
  sin: "sin($)",
  sinh: "sinh(clamp($, -80.0, 80.0))",
  sqrt: "sqrt(abs($))",
  tan: "tan($)",
  tanh: "tanh(clamp($, -20.0, 20.0))",
  trunc: "trunc($)",
};
/** Several values of one type, the same type out. */
const TOGETHER: Record<string, [count: number, code: string]> = {
  atan2: [2, "sAngle($0, $1)"],
  clamp: [3, "min(max($0, $1), $2)"],
  fmod: [2, "sRest($0, $1)"],
  ldexp: [2, "($0 * exp2($1))"],
  lerp: [3, "mix($0, $1, $2)"],
  mad: [3, "($0 * $1 + $2)"],
  max: [2, "max($0, $1)"],
  min: [2, "min($0, $1)"],
  mix: [3, "mix($0, $1, $2)"],
  mod: [2, "mod($0, $1)"],
  pow: [2, "sPower($0, $1)"],
  reflect: [2, "reflect($0, $1)"],
  smoothstep: [3, "sSmooth($0, $1, $2)"],
  step: [2, "step($0, $1)"],
};
/** Several values of one type, a number out. */
const NUMBER: Record<string, [count: number, code: string]> = { distance: [2, "distance($0, $1)"], dot: [2, "dot($0, $1)"], length: [1, "length($0)"] };

const HELPERS = `
#define EACH(F) F(float) F(vec2) F(vec3) F(vec4)
#define F(T) T sLog(T x) { return log(max(abs(x), T(1e-30))); } T sPower(T x, T y) { return pow(max(abs(x), T(1e-30)), y); } T sRoot(T x) { return inversesqrt(max(abs(x), T(1e-30))); } T sUnit(T x) { return x / max(length(x), 1e-20); } T sInv(T x) { return clamp(1.0 / x, T(-1e30), T(1e30)); } T sRest(T x, T y) { return x - y * trunc(x / y); } T sSmooth(T a, T b, T x) { T t = clamp((x - a) / (b - a), 0.0, 1.0); return t * t * (3.0 - 2.0 * t); }
EACH(F)
#undef F
float sAngle(float y, float x) { return x == 0.0 && y == 0.0 ? 0.0 : atan(y, x); }
void sClip(float x) { if (x < 0.0) discard; }
vec2 sAngle(vec2 y, vec2 x) { return vec2(sAngle(y.x, x.x), sAngle(y.y, x.y)); }
vec3 sAngle(vec3 y, vec3 x) { return vec3(sAngle(y.xy, x.xy), sAngle(y.z, x.z)); }
vec4 sAngle(vec4 y, vec4 x) { return vec4(sAngle(y.xy, x.xy), sAngle(y.zw, x.zw)); }
`;

class Translator {
  private readonly scopes: Map<string, Variable>[] = [new Map()];
  private readonly functions = new Map<string, Known[]>();
  private readonly textures = new Map<string, TextureUse>();
  private readonly sizes: string[] = [];
  private readonly files = new Set<string>();
  private rotations = false;
  private names = 0;
  private line = 1;
  /** What is being translated: for its size and what it calls. */
  private current: Known = { func: null as unknown as Func, code: "", size: 0, calls: new Map() };
  private returns: Type = { k: "void" };

  /** Rows of `uMilk` that it writes (`q1 = 2;` in a shader): it works on copies of these. */
  private readonly written = new Set<number>();
  /** Counters of loops so far. */
  private readonly counters = new Set<string>();

  constructor(
    private readonly tree: ShaderTree,
    private readonly options: TranslateOptions,
    /** Counters that are read behind their loop. */
    private readonly later: ReadonlySet<string>,
  ) {}

  private fail(message: string): never {
    throw new ShaderTextError(message, this.line);
  }
  private get glsl(): boolean {
    return this.options.dialect === "glsl";
  }

  run(): TranslatedShader {
    const { tree, options } = this;
    const globals: string[] = [];
    const first: string[] = [];
    for (const s of tree.globals) if (s.k === "var") this.global(s, globals, first);
    for (const func of tree.functions) {
      const list = this.functions.get(func.name) ?? [];
      list.push({ func, code: `f_${clean(func.name)}`, size: 0, calls: new Map() });
      this.functions.set(func.name, list);
    }
    const heads: string[] = [];
    const bodies: string[] = [];
    // Functions with the same name and the same types: the last one counts.
    const seen = new Set<string>();
    for (const known of [...this.functions.values()].flatMap((l) => [...l].reverse())) {
      const head = this.function(known, bodies, seen);
      if (head) heads.push(`${head};`);
    }
    const body: Known = { func: null as unknown as Func, code: "", size: 0, calls: new Map() };
    this.current = body;
    this.returns = { k: "void" };
    const main = this.block(tree.body!);
    this.measure(body);

    const { textures } = this;
    if (textures.size > MOST_TEXTURES) this.fail(`It reads ${textures.size} different pictures; ${MOST_TEXTURES} are possible`);
    const warp = options.kind === "warp";
    const uniforms = [...textures.values()].map((t) => `uniform sampler${t.dim}D ${t.uniform};`);
    if (this.sizes.length) uniforms.push(`uniform vec4 uSizes[${this.sizes.length}];`);
    if (this.rotations) uniforms.push("uniform vec3 uRot[96];");
    const result = this.glsl && warp ? `ret * ${INPUTS.get("decay")!.code}` : "ret";
    const aspect = INPUTS.get("aspect")!.code;
    const copies = [...this.written];
    globals.push(...copies.map((i) => `vec4 uMilk_${i};`));
    first.unshift(...copies.map((i) => `uMilk_${i} = uMilk[ ${i} ];`));
    const own = (text: string) => (copies.length ? text.replace(/uMilk\[(\d+)\]/g, (all, i: string) => (this.written.has(Number(i)) ? `uMilk_${i}` : all)) : text);
    const glsl = `precision highp sampler3D;
uniform vec4 uMilk[23];
uniform vec3 uHue[4];
${uniforms.join("\n")}
in vec2 vUv;
in vec2 vPlace;
out vec4 fragColor;
vec3 ret = vec3(0.0), hue_shader;
vec2 uv, uv_orig;
float rad, ang;
int rounds = 0;
${HELPERS}
${globals.join("\n")}
${heads.join("\n")}
${own(bodies.join("\n"))}
void shader() ${own(main)}
void main() {
  uv = vUv;
  uv_orig = vPlace;
  vec2 place = (vPlace - 0.5) * 2.0 * ${aspect}.xy;
  rad = length(place);
  ang = ${this.glsl ? "sAngle(vPlace.x - 0.5, vPlace.y - 0.5)" : "sAngle(-place.y, place.x)"};
  ${this.glsl ? "" : "if (ang < 0.0) ang += 6.28318530718;"}
  hue_shader = mix(mix(uHue[0], uHue[1], vPlace.x), mix(uHue[2], uHue[3], vPlace.x), vPlace.y);
  ${own(first.join("\n  "))}
  shader();
  fragColor = vec4(finish(clamp(${result}, 0.0, 1.0)), 1.0);
}
`;
    return { glsl, textures: [...textures.values()], sizes: this.sizes, rotations: this.rotations, files: [...this.files].sort() };
  }

  /** The size with everything written out; fails for functions that call themselves. */
  private measure(body: Known): void {
    const done = new Map<Known, number>();
    const open = new Set<Known>();
    const sizeOf = (known: Known): number => {
      const had = done.get(known);
      if (had !== undefined) return had;
      if (open.has(known)) this.fail(`${known.func.name}() calls itself`);
      open.add(known);
      let size = known.size;
      for (const [other, times] of known.calls) size += times * sizeOf(other);
      open.delete(known);
      done.set(known, size);
      return size;
    };
    if (sizeOf(body) > MOST_PARTS) this.fail("The shader is too long when its functions are written out");
  }

  // Names --------------------------------------------------------------------------------------------------------------

  private find(name: string): Variable | null {
    for (let i = this.scopes.length - 1; i >= 0; i -= 1) {
      const found = this.scopes[i].get(name);
      if (found) return found;
    }
    return null;
  }
  private declare(name: string, type: Type, lit?: number): Variable {
    this.names += 1;
    // A number of its own for each: GLSL is stricter about names that hide others.
    const made = { code: `v${this.names}_${clean(name)}`, type, lit };
    this.scopes[this.scopes.length - 1].set(name, made);
    return made;
  }

  private sampler(name: string): Variable {
    const use = textureOf(name);
    const key = `${use.texture} ${use.linear} ${use.repeat}`;
    let had = this.textures.get(key);
    if (!had) {
      had = { ...use, uniform: `uTexture${this.textures.size}` };
      this.textures.set(key, had);
      if (isFile(use.texture)) this.files.add(use.texture);
    }
    return { code: had.uniform, type: { k: "sampler", dim: use.dim } };
  }

  private name(name: string): Variable {
    const own = this.find(name);
    if (own) return own;
    if (Object.hasOwn(OWN, name)) return { code: name, type: OWN[name] };
    const input = INPUTS.get(name) ?? INPUTS.get(name.toLowerCase());
    if (input) {
      if (input.code.includes("uRot")) this.rotations = true;
      return { ...input, fixed: true };
    }
    if (/^sampler_/i.test(name)) return this.sampler(name);
    if (/^texsize_/i.test(name)) {
      const { texture } = textureOf(name.replace(/^texsize_/i, "sampler_"));
      if (texture === "main") return { ...INPUTS.get("texsize")!, fixed: true };
      let at = this.sizes.indexOf(texture);
      if (at < 0) at = this.sizes.push(texture) - 1;
      return { code: `uSizes[${at}]`, type: vec(4), fixed: true };
    }
    if (this.counters.has(name) && !this.later.has(name)) throw new CounterUsed(name);
    return this.fail(`There is no “${name.slice(0, 40)}”`);
  }

  // Declarations -------------------------------------------------------------------------------------------------------

  private arrayOf(type: Type, d: Declared): Type {
    if (d.sizes.length > 1) this.fail("Lists of lists aren’t possible");
    if (!d.sizes.length) return type;
    const [size] = d.sizes;
    const n = size ? this.expr(size).lit : d.first?.k === "list" ? d.first.items.length : undefined;
    if (n === undefined || !(n >= 1 && n <= MOST_ARRAY)) this.fail(`The length of ${d.name} isn’t a fixed number`);
    return { k: "array", of: type, size: Math.floor(n) };
  }

  /** Global variables are made without a value and get it when the shader starts: GLSL only allows fixed ones there. */
  private global(s: Stmt & { k: "var" }, out: string[], first: string[]): void {
    for (const d of s.list) {
      this.line = d.line;
      if (s.type.k === "sampler") {
        // Its name says everything about it. Whatever has another name is a picture of that name.
        if (!/^sampler_/i.test(d.name)) this.scopes[0].set(d.name, this.sampler(d.name));
        continue;
      }
      // What is there anyway may be declared again.
      if (!d.first && (INPUTS.has(d.name) || /^texsize_/i.test(d.name) || Object.hasOwn(OWN, d.name))) continue;
      const type = this.arrayOf(s.type, d);
      const value = d.first ? this.initial(d.first, type) : null;
      const made = this.declare(d.name, type, s.fixed && value?.lit !== undefined ? value.lit : undefined);
      out.push(`${glslType(type)} ${made.code};`);
      first.push(`${made.code} = ${value?.c ?? this.zero(type)};`);
    }
  }

  private zero(type: Type): string {
    if (type.k === "array") return `${glslType(type)}(${Array.from({ length: type.size }, () => this.zero(type.of)).join(", ")})`;
    if (!isNum(type)) return this.fail("Only numbers can be variables");
    if (type.rows === 0 && type.n === 1) return type.s === "float" ? "0.0" : type.s === "int" ? "0" : "false";
    return `${glslType(type)}(${type.s === "float" ? "0.0" : type.s === "int" ? "0" : "false"})`;
  }

  private initial(e: Expr, type: Type): Value {
    if (e.k !== "list") {
      const v = this.expr(e);
      return type.k === "array" ? (v.t.k === "array" ? v : this.fail("A list can’t get this value")) : this.conv(v, type);
    }
    const flat: Value[] = [];
    const collect = (list: Expr & { k: "list" }) => {
      for (const item of list.items)
        if (item.k === "list") collect(item);
        else flat.push(this.expr(item));
    };
    collect(e);
    const make = (t: Type, from: Value[]): string => {
      if (!isNum(t)) return this.fail("Only numbers can stand in a list");
      if (from.length === 1) return this.conv(from[0], t).c;
      return this.build(t, from).c;
    };
    if (type.k !== "array") return { c: make(type, flat), t: type };
    if (!isNum(type.of)) return this.fail("Only numbers can stand in a list");
    const each = flat.length === type.size ? 1 : flat.length / type.size;
    if (!Number.isInteger(each) || each < 1) this.fail(`The list has ${flat.length} values, not ${type.size}`);
    const items = Array.from({ length: type.size }, (_, i) => make(type.of, flat.slice(i * each, (i + 1) * each)));
    return { c: `${glslType(type)}(${items.join(", ")})`, t: type };
  }

  private function(known: Known, bodies: string[], seen: Set<string>): string | null {
    const { func } = known;
    this.line = func.line;
    this.current = known;
    this.returns = func.type;
    this.scopes.push(new Map());
    const params = func.params.map((p) => {
      const made = this.declare(p.name, p.type);
      return `${p.how === "in" ? "" : `${p.how} `}${glslType(p.type)} ${made.code}`;
    });
    const key = `${known.code}(${func.params.map((p) => glslType(p.type)).join()})`;
    if (seen.has(key)) {
      this.scopes.pop();
      return null;
    }
    seen.add(key);
    const head = `${glslType(func.type)} ${known.code}(${params.join(", ")})`;
    const body = this.block(func.body);
    // Drivers want a value at the end of every way through.
    const end = func.type.k === "void" ? "" : `return ${this.zero(func.type)}; `;
    bodies.push(`${head} ${end ? `${body.slice(0, -1)}${end}}` : body}`);
    this.scopes.pop();
    return head;
  }

  // Statements ---------------------------------------------------------------------------------------------------------

  private block(s: Stmt): string {
    this.scopes.push(new Map());
    const list = s.k === "block" ? s.list : [s];
    const out = list.map((one) => this.statement(one));
    this.scopes.pop();
    return `{\n${out.join("\n")}\n}`;
  }

  private statement(s: Stmt): string {
    this.line = s.line;
    this.current.size += 1;
    switch (s.k) {
      case "block":
        return this.block(s);
      case "expr":
        return `${this.expr(s.e).c};`;
      case "var":
        return `${this.variables(s)};`;
      case "if": {
        const test = this.yes(this.expr(s.test));
        const yes = this.block(s.yes);
        return `if (${test}) ${yes}${s.no ? ` else ${this.block(s.no)}` : ""}`;
      }
      case "for": {
        this.scopes.push(new Map());
        const first = s.first ? (s.first.k === "var" ? this.variables(s.first) : s.first.k === "expr" ? this.expr(s.first.e).c : "") : "";
        const test = s.test ? this.yes(this.expr(s.test)) : "true";
        const after = s.after.map((e) => this.expr(e).c).join(", ");
        const body = this.block(s.body);
        const inner = this.scopes.pop()!;
        const outer = this.scopes[this.scopes.length - 1];
        let before = "";
        for (const [name, v] of inner) {
          this.counters.add(name);
          if (this.later.has(name)) {
            outer.set(name, v);
            before += `${glslType(v.type)} ${v.code} = ${this.zero(v.type)};\n`;
          }
        }
        const start = before ? first.replace(/^\w+ /, "") : first;
        return `${before}for (${start}; ${test}; ${after}) ${GUARD(body)}`;
      }
      case "while": {
        if (s.after) {
          const body = this.block(s.body);
          return `do ${GUARD(body)} while (${this.yes(this.expr(s.test))});`;
        }
        const test = this.yes(this.expr(s.test));
        return `while (${test}) ${GUARD(this.block(s.body))}`;
      }
      case "return":
        if (!s.e || this.returns.k === "void") return "return;";
        return `return ${this.conv(this.expr(s.e), this.returns).c};`;
      case "word":
        return `${s.word};`;
    }
  }
  private variables(s: Stmt & { k: "var" }): string {
    if (s.type.k === "sampler") this.fail("A picture can’t be a variable");
    const parts: string[] = [];
    let kind = "";
    for (const d of s.list) {
      this.line = d.line;
      const type = this.arrayOf(s.type, d);
      const value = d.first ? this.initial(d.first, type) : null;
      const made = this.declare(d.name, type, s.fixed ? value?.lit : undefined);
      const text = `${made.code} = ${value?.c ?? this.zero(type)}`;
      if (type.k === "array" || !kind) {
        parts.push(`${parts.length ? "; " : ""}${glslType(type)} ${text}`);
        kind = type.k === "array" ? "" : "same";
      } else parts.push(`, ${text}`);
    }
    return parts.join("");
  }

  // Types --------------------------------------------------------------------------------------------------------------

  /** `v` as this type, the way HLSL does it without asking. */
  private conv(v: Value, to: Type): Value {
    if (!isNum(to) || !isNum(v.t)) {
      if (to.k === v.t.k && to.k === "sampler") return v;
      return this.fail(`${nameOf(v.t)} can’t be used as ${nameOf(to)}`);
    }
    const from = v.t;
    let { c } = v;
    if (from.s !== to.s) {
      const t: NumType = { ...from, s: to.s };
      if (v.lit !== undefined && from.n === 1 && !from.rows) {
        const lit = to.s === "bool" ? Number(v.lit !== 0) : to.s === "int" ? Math.trunc(v.lit) : v.lit;
        return this.shape({ c: to.s === "bool" ? String(lit !== 0) : to.s === "int" ? String(lit) : floatText(lit), t, lit }, to);
      }
      if (from.rows) this.fail("A matrix only has numbers");
      if (to.s === "bool") c = from.n === 1 ? `(${c} != ${this.zero(from)})` : `notEqual(${c}, ${this.zero(from)})`;
      else c = `${glslType(t)}(${c})`;
      return this.shape({ c, t }, to);
    }
    return this.shape(v, to);
  }

  /** Another number of components, the kind of number stays. */
  private shape(v: Value, to: NumType): Value {
    const from = v.t as NumType;
    if (from.n === to.n && from.rows === to.rows) return v;
    const name = glslType(to);
    if (!from.rows && from.n === 1) {
      const count = to.rows ? to.rows * to.n : 1;
      return { c: `${name}(${Array<string>(count).fill(v.c).join(", ")})`, t: to };
    }
    if (from.rows && to.rows) {
      if (from.rows < to.rows || from.n < to.n) this.fail(`${nameOf(from)} is too small for ${nameOf(to)}`);
      return { c: `${name}(${v.c})`, t: to };
    }
    if (from.rows && !to.rows) {
      if (to.n === 1) return { c: `${v.c}[0][0]`, t: to };
      if (from.n * from.rows === to.n) return { c: `${name}(${v.c}[0], ${v.c}[1])`, t: to };
      if (from.n >= to.n) return this.shape({ c: `${v.c}[0]`, t: { ...from, rows: 0 } }, to);
    }
    if (to.rows && from.n === to.rows * to.n) return { c: `${name}(${v.c})`, t: to };
    if (to.rows || from.n < to.n) this.fail(`${nameOf(from)} is too small for ${nameOf(to)}`);
    return { c: `${v.c}.${"xyzw".slice(0, to.n)}`, t: to };
  }

  private yes(v: Value): string {
    return this.conv(v, BOOL).c;
  }

  /** The type two values meet at: the longer kind of number, the shorter vector, and a number fits everything. */
  private meet(values: Value[], s?: NumType["s"]): NumType {
    let n = 1;
    let rows = 0;
    let kind: NumType["s"] = "bool";
    for (const { t } of values) {
      if (!isNum(t)) return this.fail(`${nameOf(t)} can’t be calculated with`);
      if (t.s === "float" || (t.s === "int" && kind === "bool")) kind = t.s;
      if (t.n === 1 && !t.rows) continue;
      if (n === 1 && !rows) {
        n = t.n;
        rows = t.rows;
      } else if (Boolean(rows) === Boolean(t.rows)) {
        n = Math.min(n, t.n);
        rows = Math.min(rows, t.rows);
      } else {
        // A matrix and a vector: only when they have as many numbers.
        const [a, b] = rows ? [rows * n, t.n] : [t.rows * t.n, n];
        if (a !== b) return this.fail("A matrix and a vector only go together with mul()");
        n = b;
        rows = 0;
      }
    }
    return { k: "num", s: s ?? kind, n, rows };
  }

  private count(e: Expr & { k: "make" }, args: Value[]): number {
    let sum = 0;
    for (const { t } of args) {
      if (!isNum(t)) this.fail(`${nameOf(t)} can’t stand in ${nameOf(e.type)}()`);
      sum += (t.rows || 1) * t.n;
    }
    return sum;
  }

  /** `float3(a, b.xy)` */
  private build(type: NumType, args: Value[]): Value {
    const need = (type.rows || 1) * type.n;
    let have = 0;
    const parts: string[] = [];
    for (const v of args) {
      const t = v.t as NumType;
      const size = (t.rows || 1) * t.n;
      if (have >= need) break;
      // A matrix among other things isn't possible in GLSL; its rows are.
      if (t.rows) for (let i = 0; i < t.rows; i += 1) parts.push(`${v.c}[${i}]`);
      else parts.push(this.conv(v, { ...t, s: type.s }).c);
      have += size;
    }
    if (have < need) this.fail(`${nameOf(type)}() needs ${need} numbers, not ${have}`);
    return { c: `${glslType(type)}(${parts.join(", ")})`, t: type };
  }

  // Expressions --------------------------------------------------------------------------------------------------------

  private expr(e: Expr): Value {
    this.line = e.line;
    this.current.size += 1;
    switch (e.k) {
      case "num": {
        const lit = Number(e.text);
        const whole = /^(\d+|0x[0-9a-f]+)$/i.test(e.text) && lit < 2147483648;
        return whole ? { c: String(lit), t: INT, lit } : { c: floatText(lit), t: FLOAT, lit };
      }
      case "bool":
        return { c: String(e.v), t: BOOL };
      case "name": {
        const v = this.name(e.name);
        return { c: v.code, t: v.type, lit: v.lit };
      }
      case "un":
        return this.unary(e);
      case "count": {
        const to = this.target(e.a);
        if (to.t.k !== "num" || to.t.s === "bool") this.fail("This can’t be counted up");
        return { c: e.before ? `(${e.op}${to.c})` : `(${to.c}${e.op})`, t: to.t };
      }
      case "bin":
        return this.binary(e.op, this.expr(e.a), this.expr(e.b));
      case "set":
        return this.assign(e);
      case "pick":
        return this.pick(e);
      case "make": {
        const args = e.args.map((a) => this.expr(a));
        if (args.length === 1 && (e.cast || this.count(e, args) === 1)) {
          // GLSL's own matrix from one number has it on the diagonal only.
          if (this.glsl && e.type.rows && (args[0].t as NumType).n === 1) return { c: `${glslType(e.type)}(${this.conv(args[0], FLOAT).c})`, t: e.type };
          return this.conv(args[0], e.type);
        }
        this.count(e, args);
        if (args.length === 1 && e.type.rows && (args[0].t as NumType).rows) return this.conv(args[0], e.type);
        if (args.length === 1 && !e.type.rows) return this.conv(args[0], e.type);
        return this.build(e.type, args);
      }
      case "part":
        return this.part(this.expr(e.of), e.name);
      case "at":
        return this.at(this.expr(e.of), this.expr(e.index));
      case "call":
        return this.call(e);
      case "list":
        return this.fail("A list can’t stand here");
    }
  }

  private unary(e: Expr & { k: "un" }): Value {
    const v = this.expr(e.a);
    if (!isNum(v.t)) return this.fail(`${nameOf(v.t)} can’t be calculated with`);
    if (e.op === "!") return v.t.n === 1 && !v.t.rows ? { c: `(!${this.yes(v)})`, t: BOOL } : { c: `not(${this.conv(v, { ...v.t, s: "bool" }).c})`, t: { ...v.t, s: "bool" } };
    if (e.op === "+") return v;
    if (e.op === "~") return { c: `(~${this.conv(v, INT).c})`, t: INT };
    const n = v.t.s === "bool" ? this.conv(v, { ...v.t, s: "int" }) : v;
    return { c: `(-${n.c})`, t: n.t, lit: n.lit === undefined ? undefined : -n.lit };
  }

  private binary(op: string, a: Value, b: Value): Value {
    if (op === ",") return { c: `(${a.c}, ${b.c})`, t: b.t };
    if (op === "&&" || op === "||") {
      const t = this.meet([a, b], "bool");
      if (t.n === 1) return { c: `(${this.yes(a)} ${op} ${this.yes(b)})`, t: BOOL };
      const x = this.conv(a, t).c;
      const y = this.conv(b, t).c;
      return { c: `${glslType(t)}(${[..."xyzw"].slice(0, t.n).map((k) => `${x}.${k} ${op} ${y}.${k}`).join(", ")})`, t };
    }
    if (this.glsl && op === "*" && isNum(a.t) && isNum(b.t) && (a.t.rows || b.t.rows) && a.t.n > 1 && b.t.n > 1) return this.product(a, b);
    let t = this.meet([a, b]);
    if (op in COMPARE) {
      if (t.s === "bool") t = { ...t, s: "int" };
      if (t.rows) this.fail("Matrices can’t be compared");
      const x = this.conv(a, t).c;
      const y = this.conv(b, t).c;
      return t.n === 1 ? { c: `(${x} ${op} ${y})`, t: BOOL } : { c: `${COMPARE[op]}(${x}, ${y})`, t: { ...t, s: "bool" } };
    }
    if (op === "|" || op === "&" || op === "^" || op === "<<" || op === ">>") return { c: `(${this.conv(a, INT).c} ${op} ${this.conv(b, INT).c})`, t: INT };
    if (t.s === "bool") t = { ...t, s: "int" };
    // 1/3 is a third here, not 0.
    if (op === "/" && t.s === "int" && !this.glsl && a.lit !== undefined && b.lit !== undefined) t = { ...t, s: "float" };
    if (op === "%") {
      if (t.s === "int") return { c: `(${this.conv(a, t).c} % ${this.divisor(this.conv(b, t))})`, t };
      return { c: `sRest(${this.conv(a, t).c}, ${this.conv(b, t).c})`, t };
    }
    if (t.rows && op === "*" && (a.t as NumType).rows && (b.t as NumType).rows) return { c: `matrixCompMult(${this.conv(a, t).c}, ${this.conv(b, t).c})`, t };
    // GLSL lets a single number work on a whole vector.
    const one = (v: Value) => ((v.t as NumType).n === 1 && !(v.t as NumType).rows ? this.conv(v, { ...FLOAT, s: t.s }) : this.conv(v, t));
    const x = one(a);
    const y = one(b);
    let lit: number | undefined;
    if (x.lit !== undefined && y.lit !== undefined && t.n === 1) {
      lit = op === "+" ? x.lit + y.lit : op === "-" ? x.lit - y.lit : op === "*" ? x.lit * y.lit : x.lit / y.lit;
      if (t.s === "int") lit = Math.trunc(lit);
      if (!Number.isFinite(lit)) lit = undefined;
    }
    if (op !== "/") return { c: `(${x.c} ${op} ${y.c})`, t, lit };
    if (t.s === "int") return { c: `(${x.c} / ${this.divisor(y)})`, t, lit };
    // As in Direct3D 9, where MilkDrop came from, 0 / 0 and 0 times x / 0 give 0 (and not a black picture).
    const plain = (y.lit !== undefined && y.lit !== 0) || (y.t as NumType).rows;
    return { c: plain ? `(${x.c} / ${y.c})` : `(${x.c} * sInv(${y.c}))`, t, lit };
  }
  /** Whole numbers divided by 0 aren't defined. */
  private divisor(v: Value): string {
    return v.lit !== undefined && v.lit !== 0 ? v.c : `(${v.c} == 0 ? 1 : ${v.c})`;
  }

  /** GLSL's matrix product, in the converted packs. */
  private product(a: Value, b: Value): Value {
    const x = a.t as NumType;
    const y = b.t as NumType;
    // Columns of theirs are rows of ours: `rows` counts them.
    const t: NumType = x.rows && y.rows ? { ...FLOAT, rows: y.rows, n: x.n } : x.rows ? vec(x.n) : vec(y.rows);
    return { c: `(${a.c} * ${b.c})`, t };
  }

  private pick(e: Expr & { k: "pick" }): Value {
    const test = this.expr(e.test);
    const yes = this.expr(e.yes);
    const no = this.expr(e.no);
    const t = this.meet([yes, no]);
    if (isNum(test.t) && test.t.n > 1 && !test.t.rows) {
      const n = t.n === 1 ? test.t.n : Math.min(t.n, test.t.n);
      const own: NumType = { ...FLOAT, n };
      return { c: `mix(${this.conv(no, own).c}, ${this.conv(yes, own).c}, ${this.conv(test, { ...own, s: "bool" }).c})`, t: own };
    }
    return { c: `(${this.yes(test)} ? ${this.conv(yes, t).c} : ${this.conv(no, t).c})`, t };
  }

  /** Something that can be written. */
  private target(e: Expr): Value {
    let from = e;
    while (from.k === "part" || from.k === "at") from = from.of;
    if (from.k !== "name") this.fail("Only variables can be written");
    const { fixed, code } = this.name(from.name);
    if (fixed) {
      const row = /^uMilk\[(\d+)\](\.[xyzw])?$/.exec(code);
      if (!row) this.fail(`${from.name} can’t be written`);
      this.written.add(Number(row[1]));
    }
    const v = this.expr(e);
    if (e.k === "part" && isNum(v.t) && !/^_/.test(e.name) && new Set(e.name).size !== e.name.length) this.fail(`.${e.name} can’t be written`);
    return { ...v, lit: undefined };
  }

  private assign(e: Expr & { k: "set" }): Value {
    const to = this.target(e.to);
    if (to.t.k === "array") {
      const v = this.expr(e.b);
      if (e.op || v.t.k !== "array") this.fail("A list can’t get this value");
      return { c: `(${to.c} = ${v.c})`, t: to.t };
    }
    const value = this.expr(e.b);
    const from = e.op ? this.binary(e.op, to, value) : value;
    return { c: `(${to.c} = ${this.conv(from, to.t).c})`, t: to.t };
  }

  private part(v: Value, name: string): Value {
    if (!isNum(v.t)) return this.fail(`${nameOf(v.t)} has no parts`);
    const { t } = v;
    if (t.rows) {
      const places = [...name.matchAll(/_(m?)(\d)(\d)/g)].map((m) => [Number(m[2]) - (m[1] ? 0 : 1), Number(m[3]) - (m[1] ? 0 : 1)]);
      if (!places.length || places.length > 4 || places.some(([r, c]) => r < 0 || c < 0 || r >= t.rows || c >= t.n)) return this.fail(`${nameOf(t)} has no .${name}`);
      const parts = places.map(([r, c]) => `${v.c}[${r}][${c}]`);
      return parts.length === 1 ? { c: parts[0], t: FLOAT } : { c: `vec${parts.length}(${parts.join(", ")})`, t: vec(parts.length) };
    }
    const set = ["xyzw", "rgba", "stpq"].find((letters) => [...name].every((l) => letters.includes(l)));
    if (!set || name.length > 4 || [...name].some((l) => set.indexOf(l) >= t.n)) return this.fail(`${nameOf(t)} has no .${name.slice(0, 20)}`);
    const parts = [...name].map((l) => "xyzw"[set.indexOf(l)]).join("");
    const type = { ...t, n: parts.length };
    if (t.n === 1) return parts.length === 1 ? { ...v, lit: undefined } : { c: `${glslType(type)}(${v.c})`, t: type };
    return { c: `${v.c}.${parts}`, t: type };
  }

  private at(v: Value, index: Value): Value {
    let size: number;
    let t: Type;
    if (v.t.k === "array") {
      size = v.t.size;
      t = v.t.of;
    } else if (isNum(v.t) && v.t.rows) {
      size = v.t.rows;
      t = { ...v.t, rows: 0 };
    } else if (isNum(v.t) && v.t.n > 1) {
      size = v.t.n;
      t = { ...v.t, n: 1 };
    } else return this.fail(`${nameOf(v.t)} has no parts`);
    const i = this.conv(index, INT);
    // Outside of it, drivers give anything.
    const at = i.lit !== undefined ? String(Math.max(0, Math.min(size - 1, i.lit))) : `clamp(${i.c}, 0, ${size - 1})`;
    return { c: `${v.c}[${at}]`, t };
  }

  // Calls --------------------------------------------------------------------------------------------------------------

  private call(e: Expr & { k: "call" }): Value {
    const own = this.functions.get(e.name);
    if (own) return this.callOwn(e, own);
    const args = e.args.map((a) => this.expr(a));
    const { name } = e;
    const need = (n: number) => {
      if (args.length !== n) this.fail(`${name}() takes ${n} ${n === 1 ? "value" : "values"}, not ${args.length}`);
    };
    const fill = (code: string, values: Value[]) => code.replace(/\$(\d?)/g, (_, i: string) => values[Number(i || 0)].c);
    if (Object.hasOwn(SIMPLE, name)) {
      need(1);
      const t = this.meet(args, "float");
      return { c: fill(SIMPLE[name], [this.conv(args[0], t)]), t };
    }
    if (name === "atan") {
      if (args.length === 2) return this.together(TOGETHER.atan2, args, name);
      need(1);
      const t = this.meet(args, "float");
      return { c: `atan(${this.conv(args[0], t).c})`, t };
    }
    if (Object.hasOwn(TOGETHER, name)) return this.together(TOGETHER[name], args, name);
    if (Object.hasOwn(NUMBER, name)) return { c: this.together(NUMBER[name], args, name).c, t: FLOAT };
    const sign = this.glsl ? Object.keys(COMPARE).find((op) => COMPARE[op] === name) : undefined;
    if (sign) {
      need(2);
      return this.binary(sign, args[0], args[1]);
    }
    switch (name) {
      case "tex2D":
      case "tex2d":
      case "tex3D":
      case "tex3d":
      case "tex2Dlod":
      case "tex3Dlod":
      case "tex2Dbias":
      case "tex3Dbias":
      case "tex2Dgrad":
      case "tex2Dproj":
      case "texture":
      case "texture2D":
      case "texture3D":
      case "textureLod":
        return this.read(name, args);
      case "GetMain":
      case "GetPixel":
      case "GetBlur1":
      case "GetBlur2":
      case "GetBlur3": {
        need(1);
        const i = name.startsWith("GetBlur") ? Number(name[7]) : 0;
        const from = this.sampler(i ? `sampler_blur${i}` : "sampler_main").code;
        const picture = `textureLod(${from}, ${this.conv(args[0], vec(2)).c}, 0.0).xyz`;
        return { c: i ? `(${picture} * ${INPUTS.get(`scale${i}`)!.code} + ${INPUTS.get(`bias${i}`)!.code})` : picture, t: vec(3) };
      }
      case "lum":
        need(1);
        // Of two numbers it takes the first two weights.
        return this.dot(args[0], { c: "vec3(0.32, 0.49, 0.29)", t: vec(3) });
      case "cross":
        need(2);
        return { c: `cross(${this.conv(args[0], vec(3)).c}, ${this.conv(args[1], vec(3)).c})`, t: vec(3) };
      case "mul":
        need(2);
        return this.mul(args[0], args[1]);
      case "transpose":
      case "determinant": {
        need(1);
        const { t } = args[0];
        if (!isNum(t) || !t.rows) return this.fail(`${name}() needs a matrix`);
        return name === "transpose" ? { c: `transpose(${args[0].c})`, t: { ...t, rows: t.n, n: t.rows } } : { c: `determinant(${args[0].c})`, t: FLOAT };
      }
      case "ddx":
      case "ddy":
      case "dFdx":
      case "dFdy": {
        need(1);
        const t = this.meet(args, "float");
        // Rows are counted from the top in the warp pass, and from the bottom on the screen.
        const turned = name === "ddy" && this.options.kind === "comp" ? "-" : "";
        return { c: `(${turned}${/x$/.test(name) ? "dFdx" : "dFdy"}(${this.conv(args[0], t).c}))`, t };
      }
      case "any":
      case "all": {
        need(1);
        const t = this.meet(args, "bool");
        return { c: t.n === 1 ? this.yes(args[0]) : `${name}(${this.conv(args[0], t).c})`, t: BOOL };
      }
      case "isnan":
      case "isinf": {
        need(1);
        const t = this.meet(args, "float");
        return { c: `${name}(${this.conv(args[0], t).c})`, t: { ...t, s: "bool" } };
      }
      case "refract": {
        need(3);
        const t = this.meet(args.slice(0, 2), "float");
        return { c: `refract(${this.conv(args[0], t).c}, ${this.conv(args[1], t).c}, ${this.conv(args[2], FLOAT).c})`, t };
      }
      case "sincos": {
        need(3);
        const t = this.meet(args.slice(0, 1), "float");
        const x = this.conv(args[0], t).c;
        const s = this.target(e.args[1]);
        const c = this.target(e.args[2]);
        return { c: `(${s.c} = ${this.conv({ c: `sin(${x})`, t }, s.t).c}, ${c.c} = ${this.conv({ c: `cos(${x})`, t }, c.t).c})`, t: FLOAT };
      }
      case "modf": {
        need(2);
        const t = this.meet(args.slice(0, 1), "float");
        const x = this.conv(args[0], t).c;
        const whole = this.target(e.args[1]);
        return { c: `(${whole.c} = ${this.conv({ c: `trunc(${x})`, t }, whole.t).c}, ${x} - trunc(${x}))`, t };
      }
      case "clip": {
        need(1);
        const t = this.meet(args, "float");
        const v = this.conv(args[0], t).c;
        return { c: `sClip(${t.n === 1 ? v : `min(${[..."xyzw"].slice(0, t.n).map((k) => `${v}.${k}`).join(", ")})`})`, t: { k: "void" } };
      }
    }
    return this.fail(`There is no function ${name.slice(0, 40)}()`);
  }

  private dot(a: Value, b: Value): Value {
    const t = this.meet([a, b], "float");
    return { c: `dot(${this.conv(a, t).c}, ${this.conv(b, t).c})`, t: FLOAT };
  }

  private together([count, code]: [number, string], args: Value[], name: string): Value {
    if (args.length !== count) this.fail(`${name}() takes ${count} ${count === 1 ? "value" : "values"}, not ${args.length}`);
    const t = this.meet(args, "float");
    if (t.rows) this.fail(`${name}() doesn’t work with a matrix`);
    const values = args.map((a) => this.conv(a, t).c);
    return { c: code.replace(/\$(\d)/g, (_, i: string) => values[Number(i)]), t };
  }

  /** Reading a picture. Always its full size: none of ours has smaller copies, and loops may read, too. */
  private read(name: string, args: Value[]): Value {
    const [from, where] = args;
    if (args.length < 2 || from.t.k !== "sampler") return this.fail(`${name}() needs a picture and a place`);
    let place = where;
    if (/proj$/.test(name)) {
      const v = this.conv(where, vec(4)).c;
      place = { c: `(${v}.xyz / ${v}.w)`, t: vec(3) };
    }
    return { c: `textureLod(${from.c}, ${this.conv(place, vec(from.t.dim)).c}, 0.0)`, t: vec(4) };
  }

  private mul(a: Value, b: Value): Value {
    if (!isNum(a.t) || !isNum(b.t)) return this.fail("mul() needs numbers");
    const x = a.t;
    const y = b.t;
    const single = (t: NumType) => t.n === 1 && !t.rows;
    if (single(x) || single(y)) return this.binary("*", a, b);
    if (!x.rows && !y.rows) return this.dot(a, b);
    // What doesn't fit loses its end.
    if (!x.rows) {
      const k = Math.min(x.n, y.rows);
      return { c: `(${this.conv(b, { ...y, rows: k }).c} * ${this.conv(a, vec(k)).c})`, t: vec(y.n) };
    }
    if (!y.rows) {
      const k = Math.min(x.n, y.n);
      return { c: `(${this.conv(b, vec(k)).c} * ${this.conv(a, { ...x, n: k }).c})`, t: vec(x.rows) };
    }
    const k = Math.min(x.n, y.rows);
    return { c: `(${this.conv(b, { ...y, rows: k }).c} * ${this.conv(a, { ...x, n: k }).c})`, t: { ...FLOAT, rows: x.rows, n: y.n } };
  }

  private callOwn(e: Expr & { k: "call" }, list: Known[]): Value {
    const args = e.args.map((a) => this.expr(a));
    let best: Known | null = null;
    let least = Infinity;
    for (const known of list) {
      const { params } = known.func;
      if (args.length > params.length || params.slice(args.length).some((p) => !p.first)) continue;
      let cost = 0;
      args.forEach((a, i) => {
        const t = params[i].type;
        if (!isNum(a.t) || !isNum(t)) cost += a.t.k === t.k ? 0 : 1000;
        else {
          if (a.t.s !== t.s) cost += 1;
          if (a.t.n !== t.n || a.t.rows !== t.rows) cost += a.t.n === 1 ? 2 : a.t.n > t.n ? 4 : 1000;
        }
      });
      if (cost < least) {
        least = cost;
        best = known;
      }
    }
    if (!best) return this.fail(`${e.name}() doesn’t take ${args.length} ${args.length === 1 ? "value" : "values"}`);
    const { func } = best;
    const codes = func.params.map((p, i) => {
      const { how, type } = p;
      if (i >= args.length) return this.conv(this.expr(p.first!), type).c;
      if (how === "in") return this.conv(args[i], type).c;
      const to = this.target(e.args[i]);
      if (glslType(to.t) !== glslType(type)) this.fail(`${e.name}() can’t write into ${nameOf(to.t)}`);
      return to.c;
    });
    this.current.calls.set(best, (this.current.calls.get(best) ?? 0) + 1);
    return { c: `${best.code}(${codes.join(", ")})`, t: func.type };
  }
}

const COMPARE: Record<string, string> = { "==": "equal", "!=": "notEqual", "<": "lessThan", ">": "greaterThan", "<=": "lessThanEqual", ">=": "greaterThanEqual" };
const GUARD = (body: string): string => `{\nif (++rounds > ${MOST_ROUNDS}) break;\n${body}\n}`;
/** GLSL keeps names with two underscores for itself. */
const clean = (name: string): string => name.replace(/_{2,}/g, "_").replace(/_$/, "");

/** HLSL's old habit: the counter of a loop is still there after it. Then it has to be made in front of the loop. */
class CounterUsed extends Error {
  constructor(readonly counter: string) {
    super(counter);
  }
}

/** Throws ShaderTextError, with the line in the shader's text. */
export function translateShader(text: string, options: TranslateOptions): TranslatedShader {
  const tree = parseShader(text, options.dialect);
  const later = new Set<string>();
  for (;;) {
    try {
      return new Translator(tree, options, later).run();
    } catch (error) {
      if (!(error instanceof CounterUsed)) throw error;
      later.add(error.counter);
    }
  }
}
