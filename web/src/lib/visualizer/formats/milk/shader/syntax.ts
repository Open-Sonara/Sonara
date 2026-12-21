/** Shader text → tree, for the two languages of MilkDrop presets: HLSL (.milk files) and GLSL (converted packs). */
import { shaderTokens, ShaderTextError, type Token } from "./tokens";

export type Dialect = "hlsl" | "glsl";

/** `rows` 0: a number (n = 1) or a vector of n; otherwise a matrix of `rows` rows with n columns, in HLSL's sense. */
export interface NumType {
  k: "num";
  s: "float" | "int" | "bool";
  n: number;
  rows: number;
}
export type Type = NumType | { k: "sampler"; dim: 2 | 3 } | { k: "void" } | { k: "array"; of: Type; size: number };

export type Expr = { line: number } & (
  | { k: "num"; text: string }
  | { k: "bool"; v: boolean }
  | { k: "name"; name: string }
  | { k: "un"; op: "-" | "+" | "!" | "~"; a: Expr }
  | { k: "count"; op: "++" | "--"; before: boolean; a: Expr }
  | { k: "bin"; op: string; a: Expr; b: Expr }
  | { k: "set"; op: string | null; to: Expr; b: Expr }
  | { k: "pick"; test: Expr; yes: Expr; no: Expr }
  | { k: "call"; name: string; args: Expr[] }
  | { k: "make"; type: NumType; args: Expr[]; cast: boolean }
  | { k: "part"; of: Expr; name: string }
  | { k: "at"; of: Expr; index: Expr }
  | { k: "list"; items: Expr[] }
);

export interface Declared {
  name: string;
  line: number;
  /** Lengths in brackets; null = `[]`. */
  sizes: (Expr | null)[];
  first: Expr | null;
}
export type Stmt = { line: number } & (
  | { k: "var"; type: Type; fixed: boolean; list: Declared[] }
  | { k: "expr"; e: Expr }
  | { k: "if"; test: Expr; yes: Stmt; no: Stmt | null }
  | { k: "for"; first: Stmt | null; test: Expr | null; after: Expr[]; body: Stmt }
  | { k: "while"; test: Expr; body: Stmt; after: boolean }
  | { k: "return"; e: Expr | null }
  | { k: "word"; word: "break" | "continue" | "discard" }
  | { k: "block"; list: Stmt[] }
);
export interface Func {
  name: string;
  line: number;
  type: Type;
  params: { name: string; type: Type; how: "in" | "out" | "inout"; first: Expr | null }[];
  body: Stmt;
}
export interface ShaderTree {
  globals: Stmt[];
  functions: Func[];
  body: Stmt | null;
}

const num = (s: NumType["s"], n = 1, rows = 0): NumType => ({ k: "num", s, n, rows });
export const FLOAT = num("float");
const TYPES = new Map<string, Type>();
for (const [name, s] of Object.entries({ float: "float", half: "float", double: "float", fixed: "float", int: "int", uint: "int", bool: "bool", dword: "int" } as const)) {
  TYPES.set(name, num(s));
  for (let n = 1; n <= 4; n += 1) {
    TYPES.set(`${name}${n}`, num(s, n));
    // One row or one column is a vector.
    for (let c = 1; c <= 4; c += 1) TYPES.set(`${name}${n}x${c}`, n === 1 ? num(s, c) : c === 1 ? num(s, n) : num(s, c, n));
  }
}
const HLSL = new Map(TYPES).set("vector", num("float", 4)).set("matrix", num("float", 4, 4));
const GLSL = new Map<string, Type>([["float", FLOAT], ["int", num("int")], ["uint", num("int")], ["bool", num("bool")]]);
for (let n = 2; n <= 4; n += 1) {
  GLSL.set(`vec${n}`, num("float", n)).set(`ivec${n}`, num("int", n)).set(`bvec${n}`, num("bool", n)).set(`mat${n}`, num("float", n, n));
  // matCxR has C columns; they are the rows of ours.
  for (let r = 2; r <= 4; r += 1) GLSL.set(`mat${n}x${r}`, num("float", r, n));
}
for (const map of [HLSL, GLSL]) map.set("void", { k: "void" }).set("sampler2D", { k: "sampler", dim: 2 }).set("sampler3D", { k: "sampler", dim: 3 }).set("sampler", { k: "sampler", dim: 2 });

const SKIPPED = new Set(["static", "uniform", "extern", "volatile", "shared", "inline", "precise", "row_major", "column_major", "highp", "mediump", "lowp", "varying", "nointerpolation", "linear", "centroid"]);
const LEVELS: Record<string, number> = { "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6, "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10 };
const TIGHTEST = 11;
const ASSIGN = new Set(["=", "+=", "-=", "*=", "/=", "%="]);
const DEEPEST = 120;
/** A sum of more parts than this is higher than drivers can take. */
const MOST_PARTS = 200;

class Parser {
  private i = 0;
  private depth = 0;
  private readonly tree: ShaderTree = { globals: [], functions: [], body: null };
  private readonly types: Map<string, Type>;

  constructor(
    private readonly tokens: Token[],
    dialect: Dialect,
  ) {
    this.types = dialect === "hlsl" ? HLSL : GLSL;
  }

  private get now(): Token {
    return this.tokens[this.i];
  }
  private get over(): boolean {
    return this.now.t === "e";
  }
  private next(ahead = 1): Token {
    return this.tokens[Math.min(this.tokens.length - 1, this.i + ahead)];
  }
  private is(s: string): boolean {
    return this.now.s === s && this.now.t !== "e";
  }
  private take(s: string): boolean {
    if (!this.is(s)) return false;
    this.i += 1;
    return true;
  }
  private need(s: string): void {
    if (!this.take(s)) this.fail(this.now.t === "e" ? `“${s}” is missing at the end` : `“${s}” is missing before “${this.now.s}”`);
  }
  private fail(message: string): never {
    throw new ShaderTextError(message, this.now.line);
  }
  private word(): string {
    if (this.now.t !== "w") this.fail(`A name is missing before “${this.now.s}”`);
    return this.tokens[this.i++].s;
  }
  private deeper<T>(run: () => T): T {
    if ((this.depth += 1) > DEEPEST) this.fail("The shader is nested too deeply");
    const result = run();
    this.depth -= 1;
    return result;
  }

  whole(): ShaderTree {
    const { tree } = this;
    while (!this.over) {
      if (this.take(";")) continue;
      if (this.is("shader_body")) {
        this.i += 1;
        tree.body = this.block();
        continue;
      }
      if (this.starts()) {
        this.top();
        continue;
      }
      // Whatever stands behind the body's end was never part of it.
      if (tree.body) break;
      // A line that isn't code ("written by …" without the sign for a comment).
      const { line } = this.now;
      while (!this.over && this.now.line === line) this.i += 1;
    }
    if (!tree.body) this.fail("There is no shader_body");
    return tree;
  }

  /** Words before a type; tells whether it was const. */
  private qualifiers(): boolean {
    let fixed = false;
    for (;;) {
      if (this.is("const")) fixed = true;
      else if (!SKIPPED.has(this.now.s)) return fixed;
      this.i += 1;
    }
  }

  private isType(token = this.now): boolean {
    return token.t === "w" && this.types.has(token.s);
  }
  private type(): Type {
    const found = this.now.t === "w" ? this.types.get(this.now.s) : undefined;
    if (!found) this.fail(`“${this.now.s.slice(0, 40)}” isn’t a type`);
    this.i += 1;
    return found;
  }

  /** Whether a declaration or a function begins here. */
  private starts(): boolean {
    return this.isType() || this.is("const") || this.is("texture") || this.is("precision") || SKIPPED.has(this.now.s);
  }

  private top(): void {
    const { line } = this.now;
    if (this.is("texture") || this.is("precision")) {
      while (this.now.t !== "e" && !this.take(";")) this.i += 1;
      return;
    }
    const fixed = this.qualifiers();
    const type = this.type();
    if (this.now.t === "w" && this.next().s === "(") {
      this.function(type);
      return;
    }
    this.tree.globals.push({ k: "var", line, type, fixed, list: this.declared() });
    if (!this.take(";") && !this.is("shader_body")) this.need(";");
  }

  private function(type: Type): void {
    const { line } = this.now;
    const name = this.word();
    const params: Func["params"] = [];
    this.need("(");
    if (this.is("void") && this.next().s === ")") this.i += 1;
    while (!this.take(")")) {
      let how: "in" | "out" | "inout" = "in";
      for (;;) {
        this.qualifiers();
        if (this.is("in") || this.is("out") || this.is("inout")) how = this.word() as typeof how;
        else break;
      }
      let own = this.type();
      const param = this.word();
      if (this.take("[")) {
        own = { k: "array", of: own, size: Number(this.now.s) || 1 };
        this.i += 1;
        this.need("]");
      }
      if (this.take(":")) this.word();
      const first = this.take("=") ? this.assignment() : null;
      params.push({ name: param, type: own, how, first });
      if (!this.is(")")) this.need(",");
    }
    if (this.take(":")) this.word();
    if (this.take(";")) return;
    this.tree.functions.push({ name, line, type, params, body: this.block() });
  }

  /** `a = 1, b[3]` after a type. */
  private declared(): Declared[] {
    const list: Declared[] = [];
    do {
      const { line } = this.now;
      const name = this.word();
      const sizes: (Expr | null)[] = [];
      while (this.take("[")) {
        sizes.push(this.is("]") ? null : this.expression());
        this.need("]");
      }
      // `: register(s0)`
      if (this.take(":")) {
        this.word();
        if (this.take("(")) while (!this.take(")")) this.i += this.now.t === "e" ? this.fail("“)” is missing") : 1;
      }
      let first: Expr | null = null;
      if (this.take("=")) {
        if (this.take("sampler_state")) this.skipBraces();
        else first = this.is("{") ? this.items() : this.assignment();
      }
      list.push({ name, line, sizes, first });
    } while (this.take(","));
    return list;
  }
  private skipBraces(): void {
    this.need("{");
    for (let open = 1; open > 0; this.i += 1) {
      if (this.now.t === "e") this.fail("“}” is missing at the end");
      open += this.is("{") ? 1 : this.is("}") ? -1 : 0;
    }
  }
  private items(): Expr {
    return this.deeper(() => {
      const { line } = this.now;
      const items: Expr[] = [];
      this.need("{");
      while (!this.take("}")) {
        items.push(this.is("{") ? this.items() : this.assignment());
        if (!this.is("}")) this.need(",");
      }
      return { k: "list", line, items };
    });
  }

  private block(): Stmt {
    const { line } = this.now;
    this.need("{");
    const list: Stmt[] = [];
    // A file that ends early lost its last brackets; what's there is still good.
    while (this.now.t !== "e" && !this.take("}")) {
      const s = this.statement();
      if (s) list.push(s);
    }
    return { k: "block", line, list };
  }

  private body(): Stmt {
    return this.statement() ?? { k: "block", line: this.now.line, list: [] };
  }

  private statement(): Stmt | null {
    return this.deeper(() => this.one());
  }

  private one(): Stmt | null {
    const { line } = this.now;
    if (this.take(";")) return null;
    if (this.is("{")) return this.block();
    // [unroll], [loop] …
    while (this.take("[")) {
      while (this.now.t !== "e" && !this.take("]")) this.i += 1;
    }
    if (this.take("if")) {
      const test = this.inBrackets();
      const yes = this.body();
      return { k: "if", line, test, yes, no: this.take("else") ? this.body() : null };
    }
    if (this.take("for")) {
      this.need("(");
      const first = this.is(";") ? null : this.simple();
      this.need(";");
      const test = this.is(";") ? null : this.expression();
      this.need(";");
      const after: Expr[] = [];
      while (!this.is(")")) {
        after.push(this.assignment());
        if (!this.take(",")) break;
      }
      this.need(")");
      return { k: "for", line, first, test, after, body: this.body() };
    }
    if (this.take("while")) {
      const test = this.inBrackets();
      return { k: "while", line, test, body: this.body(), after: false };
    }
    if (this.take("do")) {
      const body = this.body();
      this.need("while");
      const test = this.inBrackets();
      this.take(";");
      return { k: "while", line, test, body, after: true };
    }
    if (this.take("return")) {
      const e = this.is(";") ? null : this.expression();
      this.end();
      return { k: "return", line, e };
    }
    if (this.is("break") || this.is("continue") || this.is("discard")) {
      const word = this.word() as "break";
      this.end();
      return { k: "word", line, word };
    }
    const s = this.simple();
    this.end();
    return s;
  }
  private end(): void {
    if (!this.is("}") && this.now.t !== "e") this.need(";");
  }
  private inBrackets(): Expr {
    this.need("(");
    const e = this.expression();
    this.need(")");
    return e;
  }

  /** A declaration or an expression. */
  private simple(): Stmt {
    const { line } = this.now;
    const from = this.i;
    const fixed = this.qualifiers();
    if (this.i > from || (this.isType() && this.next().t === "w")) return { k: "var", line, type: this.type(), fixed, list: this.declared() };
    return { k: "expr", line, e: this.expression() };
  }

  /** `a, b, c` */
  private expression(): Expr {
    let e = this.assignment();
    while (this.is(",")) {
      const { line } = this.now;
      this.i += 1;
      e = { k: "bin", op: ",", line, a: e, b: this.assignment() };
    }
    return e;
  }

  private assignment(): Expr {
    return this.deeper(() => {
      const { line } = this.now;
      const left = this.binary(1);
      if (this.take("?")) {
        const yes = this.assignment();
        this.need(":");
        return { k: "pick", line, test: left, yes, no: this.assignment() };
      }
      if (this.now.t !== "o" || !ASSIGN.has(this.now.s)) return left;
      const op = this.tokens[this.i++].s;
      return { k: "set", line, op: op === "=" ? null : op[0], to: left, b: this.assignment() };
    });
  }

  private binary(level: number): Expr {
    if (level >= TIGHTEST) return this.unary();
    let left = this.binary(level + 1);
    for (let parts = 0; ; parts += 1) {
      const { t, s, line } = this.now;
      if (t !== "o" || LEVELS[s] !== level) return left;
      if (parts > MOST_PARTS) this.fail("The sum has too many parts");
      this.i += 1;
      left = { k: "bin", line, op: s, a: left, b: this.binary(level + 1) };
    }
  }

  private unary(): Expr {
    return this.deeper(() => {
      const { t, s, line } = this.now;
      if (t === "o") {
        if (s === "-" || s === "+" || s === "!" || s === "~") {
          this.i += 1;
          return { k: "un", line, op: s, a: this.unary() };
        }
        if (s === "++" || s === "--") {
          this.i += 1;
          return { k: "count", line, op: s, before: true, a: this.unary() };
        }
        // (float3)x
        if (s === "(" && this.isType(this.next()) && this.next(2).s === ")") {
          this.i += 1;
          const type = this.type();
          this.i += 1;
          if (type.k !== "num") this.fail("Only numbers can be converted");
          return { k: "make", line, type, args: [this.unary()], cast: true };
        }
      }
      return this.after(this.primary());
    });
  }

  private after(node: Expr): Expr {
    let e = node;
    for (let parts = 0; ; parts += 1) {
      if (parts > DEEPEST) this.fail("The shader is nested too deeply");
      const { line } = this.now;
      if (this.take(".")) e = { k: "part", line, of: e, name: this.word() };
      else if (this.take("[")) {
        e = { k: "at", line, of: e, index: this.expression() };
        this.need("]");
      } else if (this.is("++") || this.is("--")) {
        const op = this.tokens[this.i++].s as "++";
        e = { k: "count", line, op, before: false, a: e };
      } else return e;
    }
  }

  private primary(): Expr {
    const { t, s, line } = this.now;
    if (t === "n") {
      this.i += 1;
      return { k: "num", line, text: s };
    }
    if (this.take("(")) {
      const e = this.expression();
      this.need(")");
      return e;
    }
    if (t !== "w") this.fail(t === "e" ? "The shader ends too early" : `Something is wrong before “${s}”`);
    if (this.isType()) {
      const type = this.type();
      if (type.k !== "num") this.fail(`“${s}” can’t stand here`);
      return { k: "make", line, type, args: this.args(), cast: false };
    }
    this.i += 1;
    if (s === "true" || s === "false") return { k: "bool", line, v: s === "true" };
    if (this.is("(")) return { k: "call", line, name: s, args: this.args() };
    return { k: "name", line, name: s };
  }

  private args(): Expr[] {
    const args: Expr[] = [];
    this.need("(");
    while (!this.take(")")) {
      args.push(this.assignment());
      if (!this.is(")")) this.need(",");
    }
    return args;
  }
}

/** Throws ShaderTextError. */
export function parseShader(text: string, dialect: Dialect): ShaderTree {
  return new Parser(shaderTokens(text), dialect).whole();
}
