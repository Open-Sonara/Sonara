/**
 * Reads MilkDrop's equations (the "EEL2" expression language): text → tree. Case doesn't matter, everything is a number,
 * `;` separates statements also inside parentheses, and the last one is the value. Nothing here runs anything.
 *
 * What binds how tightly, loosest first: `=` and its relatives, `?:`, `||`, `&&`, `|`, `&`, `== !=`, `> >=`, `< <=`,
 * `+ -`, `* /`, `%`, `!`, `^` (from the left), a sign, `x[i]`.
 */
import { type Binary, checked, FUNCTIONS, type FunctionName, isWritable, MilkError, type Node, seq } from "./tree";

interface Token {
  /** "n" number, "w" word, "o" operator, "e" the end. */
  t: "n" | "w" | "o" | "e";
  s: string;
  v: number;
  at: number;
}

/** Deeper nesting than this isn't an equation any more; it would exhaust the stack. */
const DEEPEST = 200;
export const MAX_TOKENS = 200_000;

const OPERATORS = ["===", "!==", "<<", ">>", "==", "!=", "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", "%=", "^=", "|=", "&="];
const CONSTANTS: Record<string, number> = { $pi: Math.PI, $e: Math.E, $phi: (1 + Math.sqrt(5)) / 2 };

export function tokenize(text: string): Token[] {
  const out: Token[] = [];
  const n = text.length;
  let i = 0;
  while (i < n) {
    const c = text.charCodeAt(i);
    if (c <= 32 || c === 0xa0) {
      i += 1;
      continue;
    }
    const at = i;
    if (c === 47 && text.charCodeAt(i + 1) === 42) {
      const end = text.indexOf("*/", i + 2);
      i = end < 0 ? n : end + 2;
      continue;
    }
    if ((c >= 48 && c <= 57) || (c === 46 && isDigit(text.charCodeAt(i + 1)))) {
      while (isDigit(text.charCodeAt(i))) i += 1;
      if (text.charCodeAt(i) === 46) i += 1;
      while (isDigit(text.charCodeAt(i))) i += 1;
      const power = /^[eE][+-]?\d+/.exec(text.slice(i, i + 12));
      if (power) i += power[0].length;
      out.push({ t: "n", s: "", v: Number(text.slice(at, i)), at });
    } else if (isLetter(c)) {
      while (isLetter(text.charCodeAt(i)) || isDigit(text.charCodeAt(i))) i += 1;
      out.push({ t: "w", s: text.slice(at, i).toLowerCase(), v: 0, at });
    } else if (c === 36) {
      const found = /^\$(?:x([0-9a-f]+)|'(.)'|([a-z]+))/i.exec(text.slice(i, i + 40));
      if (!found) throw new MilkError("“$” without a name", at);
      i += found[0].length;
      const value = found[1] ? parseInt(found[1], 16) : found[2] ? found[2].charCodeAt(0) : CONSTANTS[found[0].toLowerCase()];
      if (value === undefined) throw new MilkError(`There is no constant ${found[0].slice(0, 20)}`, at);
      out.push({ t: "n", s: "", v: value, at });
    } else {
      const long = OPERATORS.find((o) => text.startsWith(o, i));
      const s = long ?? text[i];
      if (!long && !"+-*/%^|&!<>=?:;,()[]".includes(s)) throw new MilkError(`“${s}” doesn’t belong into an equation`, at);
      i += s.length;
      out.push({ t: "o", s, v: 0, at });
    }
    if (out.length > MAX_TOKENS) throw new MilkError("The equations are too long", at);
  }
  out.push({ t: "e", s: "", v: 0, at: n });
  return out;
}

const isDigit = (c: number) => c >= 48 && c <= 57;
const isLetter = (c: number) => (c >= 97 && c <= 122) || (c >= 65 && c <= 90) || c === 95;

/** Two-sided operators by level; higher binds tighter. */
const LEVELS: Record<string, number> = { "||": 1, "&&": 2, "|": 3, "&": 4, "==": 5, "!=": 5, "===": 5, "!==": 5, ">": 6, ">=": 6, "<": 7, "<=": 7, "+": 8, "-": 8, "*": 9, "/": 9, "%": 10 };
const ASSIGN: Record<string, Binary | null> = { "=": null, "+=": "+", "-=": "-", "*=": "*", "/=": "/", "%=": "%", "^=": "^", "|=": "|", "&=": "&" };
const TIGHTEST = 11;
/** What the language calls its comparisons itself; a few presets do so, too. */
const INNER: Record<string, Binary> = { _aboeq: ">=", _beleq: "<=", _noteq: "!=", _equal: "==", _above: ">", _below: "<" };

class Parser {
  private i = 0;
  private depth = 0;

  constructor(private readonly tokens: Token[]) {}

  private get now(): Token {
    return this.tokens[this.i];
  }
  private is(s: string): boolean {
    const t = this.now;
    return t.t === "o" && t.s === s;
  }
  private take(s: string): boolean {
    if (!this.is(s)) return false;
    this.i += 1;
    return true;
  }
  private need(s: string): void {
    if (!this.take(s)) this.fail(`“${s}” is missing`);
  }
  private fail(message: string): never {
    throw new MilkError(message, this.now.at);
  }

  whole(): Node {
    const all = this.statements();
    if (this.now.t !== "e") this.fail(this.is(")") ? "One “)” too many" : `Something is wrong before “${this.now.s || this.now.v}”`);
    return checked(all);
  }

  /** `a; b; c`, up to something that ends a list. */
  private statements(): Node {
    const list: Node[] = [];
    for (;;) {
      while (this.take(";")) {
        /* empty statements */
      }
      if (this.now.t === "e" || this.is(")") || this.is(",") || this.is("]")) break;
      list.push(this.expression());
      if (!this.is(";")) break;
    }
    return list.length ? seq(list) : { k: "num", v: 0 };
  }

  private expression(): Node {
    if ((this.depth += 1) > DEEPEST) this.fail("The equations are nested too deeply");
    const left = this.choice();
    const op = this.now.t === "o" ? ASSIGN[this.now.s] : undefined;
    let node = left;
    if (op !== undefined) {
      // `a + b = c` writes b: what stands right before the sign is what's written.
      const to = lastWritable(left);
      if (!to) this.fail("Only variables can be written with “=”");
      this.i += 1;
      const value = this.expression();
      node = to.wrap({ k: "set", op, to: to.node, b: value });
    }
    this.depth -= 1;
    return node;
  }

  private choice(): Node {
    const test = this.binary(1);
    if (!this.take("?")) return test;
    const yes = this.is(":") ? ({ k: "num", v: 0 } as const) : this.expression();
    const no = this.take(":") ? this.expression() : ({ k: "num", v: 0 } as const);
    return { k: "if", test, yes, no };
  }

  private binary(level: number): Node {
    if (level >= TIGHTEST) return this.not();
    let left = this.binary(level + 1);
    for (;;) {
      const t = this.now;
      if (t.t !== "o" || LEVELS[t.s] !== level) return left;
      this.i += 1;
      const right = this.binary(level + 1);
      const op = (t.s === "===" ? "==" : t.s === "!==" ? "!=" : t.s) as Binary;
      left = { k: "bin", op, a: left, b: right };
    }
  }

  private not(): Node {
    if (!this.is("!")) return this.power();
    if ((this.depth += 1) > DEEPEST) this.fail("The equations are nested too deeply");
    this.i += 1;
    const a = this.not();
    this.depth -= 1;
    return { k: "not", a };
  }

  private power(): Node {
    let left = this.sign();
    while (this.take("^")) left = { k: "bin", op: "^", a: left, b: this.is("!") ? this.not() : this.sign() };
    return left;
  }

  private sign(): Node {
    let negative = false;
    for (;;) {
      if (this.take("-")) negative = !negative;
      else if (!this.take("+")) break;
    }
    const a = this.is("!") ? this.not() : this.indexed();
    if (!negative) return a;
    return a.k === "num" ? { k: "num", v: -a.v } : { k: "neg", a };
  }

  private indexed(): Node {
    let node = this.primary();
    while (this.take("[")) {
      const index = this.statements();
      this.need("]");
      const shared = node.k === "var" && node.name === "gmem";
      node = { k: "mem", shared, at: shared ? index : { k: "bin", op: "+", a: node, b: index } };
    }
    return node;
  }

  private primary(): Node {
    const t = this.now;
    if (t.t === "n") {
      this.i += 1;
      return { k: "num", v: t.v };
    }
    if (t.t === "w") {
      this.i += 1;
      return this.is("(") ? this.call(t.s, t.at) : { k: "var", name: t.s };
    }
    if (this.take("(")) {
      if ((this.depth += 1) > DEEPEST) this.fail("The equations are nested too deeply");
      const inner = this.statements();
      this.depth -= 1;
      this.need(")");
      return inner;
    }
    return this.fail(t.t === "e" ? "The equation ends too early" : `Something is wrong before “${t.s}”`);
  }

  private call(name: string, at: number): Node {
    this.need("(");
    if ((this.depth += 1) > DEEPEST) this.fail("The equations are nested too deeply");
    const args: Node[] = [];
    if (!this.is(")"))
      do args.push(this.statements());
      while (this.take(","));
    this.depth -= 1;
    this.need(")");
    const count = (n: number) => {
      if (args.length !== n) throw new MilkError(`${name}() takes ${n} ${n === 1 ? "value" : "values"}, not ${args.length}`, at);
    };
    switch (name) {
      case "if":
        count(3);
        return { k: "if", test: args[0], yes: args[1], no: args[2] };
      case "loop":
        count(2);
        return { k: "loop", count: args[0], body: args[1] };
      case "while":
        count(1);
        return { k: "while", test: null, body: args[0], after: null };
      case "exec2":
      case "exec3":
        count(name === "exec2" ? 2 : 3);
        return { k: "seq", list: args };
      case "assign":
        count(2);
        if (!isWritable(args[0])) throw new MilkError("Only variables can be written with assign()", at);
        return { k: "set", op: null, to: args[0], b: args[1] };
      case "megabuf":
      case "gmegabuf":
        count(1);
        return { k: "mem", shared: name === "gmegabuf", at: args[0] };
    }
    const compare = Object.hasOwn(INNER, name) ? INNER[name] : undefined;
    if (compare) {
      count(2);
      return { k: "bin", op: compare, a: args[0], b: args[1] };
    }
    if (!Object.hasOwn(FUNCTIONS, name) || name === "random" || name === "fmod" || name === "mod") throw new MilkError(`There is no function ${name.slice(0, 30)}()`, at);
    count(FUNCTIONS[name as FunctionName]);
    return { k: "call", f: name as FunctionName, args };
  }
}

/** The part of an expression that an assignment after it writes, and how to put the result back into the rest. */
function lastWritable(node: Node): { node: Node; wrap(inner: Node): Node } | null {
  if (isWritable(node)) return { node, wrap: (inner) => inner };
  if (node.k === "bin") {
    const found = lastWritable(node.b);
    return found && { node: found.node, wrap: (inner) => ({ ...node, b: found.wrap(inner) }) };
  }
  if (node.k === "neg" || node.k === "not") {
    const found = lastWritable(node.a);
    return found && { node: found.node, wrap: (inner) => ({ ...node, a: found.wrap(inner) }) };
  }
  return null;
}

/** Throws MilkError. */
export function parseEquations(text: string): Node {
  return new Parser(tokenize(text)).whole();
}
