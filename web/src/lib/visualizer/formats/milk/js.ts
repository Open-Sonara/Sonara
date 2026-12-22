/**
 * Reads the equations of converted presets. The converters turned them into JavaScript (`a.zoom+=.005*Math.cos(a.time)`),
 * and players run that as a program of the page, which would give a stranger's file everything the page may do. Here
 * it's only text: exactly the part of the language that converted equations use is understood and becomes the same tree
 * as MilkDrop's own equations. Anything else is refused by name.
 */
import { type Binary, checked, FUNCTIONS, type FunctionName, MilkError, type Node, seq } from "./tree";

interface Token {
  /** "n" number, "w" word, "s" text in quotes, "o" operator, "e" the end. */
  t: "n" | "w" | "s" | "o" | "e";
  s: string;
  v: number;
  at: number;
}
// A comment without its end runs to the end at once (and is refused): looking for the end again from every "/*" would take
// time that grows with the square of the text.
const TOKEN = /\s+|\/\/[^\n]*|\/\*[^]*?(?:\*\/|$)|(0x[0-9a-f]+|(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)|([a-z_$][\w$]*)|"([^"\\\n]*)"|'([^'\\\n]*)'|(===|!==|>>>|[-+*/%&|^=!<>]=|\+\+|--|&&|\|\||<<|>>|[-+*/%&|^=!<>?:;,.()[\]{}])/giy;
const MOST_TOKENS = 200_000;
const DEEPEST = 150;

function tokenize(text: string): Token[] {
  const out: Token[] = [];
  TOKEN.lastIndex = 0;
  let at = 0;
  while (at < text.length) {
    const m = TOKEN.exec(text);
    if (!m) throw new MilkError(`“${text[at]}” doesn’t belong into converted equations`, at);
    if (m[0].startsWith("/*") && (m[0].length < 4 || !m[0].endsWith("*/"))) throw new MilkError("A comment that never ends", at);
    if (m[1] !== undefined) out.push({ t: "n", s: m[1], v: Number(m[1]), at });
    else if (m[2] !== undefined) out.push({ t: "w", s: m[2], v: 0, at });
    else if (m[3] !== undefined || m[4] !== undefined) out.push({ t: "s", s: m[3] ?? m[4], v: 0, at });
    else if (m[5] !== undefined) out.push({ t: "o", s: m[5], v: 0, at });
    at = TOKEN.lastIndex;
    if (out.length > MOST_TOKENS) throw new MilkError("The equations are too long", at);
  }
  out.push({ t: "e", s: "", v: 0, at });
  return out;
}

const LEVELS: Record<string, number> = { "||": 1, "&&": 2, "|": 3, "&": 4, "==": 5, "!=": 5, "===": 5, "!==": 5, "<": 6, ">": 6, "<=": 6, ">=": 6, "+": 7, "-": 7, "*": 8, "/": 8, "%": 8 };
const TIGHTEST = 9;
const ASSIGN: Record<string, Binary | "fmod" | null> = { "=": null, "+=": "+", "-=": "-", "*=": "*", "/=": "/", "|=": "|", "&=": "&", "%=": "fmod" };
/** `Math.…` and the converters' own helpers → functions of the tree. */
const NAMES: Record<string, FunctionName> = { ...Object.fromEntries(["sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "pow", "exp", "log", "log10", "abs", "sign", "floor", "ceil"].map((n) => [`Math.${n}`, n as FunctionName])), "Math.trunc": "int", rand: "random", randint: "rand" };
for (const name of ["sqr", "sqrt", "log10", "sign", "bnot", "pow", "mod", "sigmoid", "bor", "band", "equal", "above", "below"] as const) NAMES[name] = name;
const SIGNS: Record<string, Binary> = { div: "/", bitor: "|", bitand: "&" };
const NUMBERS: Record<string, number> = { "Math.PI": Math.PI, "Math.E": Math.E, true: 1, false: 0 };

const num = (v: number): Node => ({ k: "num", v });

class Parser {
  private i = 0;
  private depth = 0;
  private readonly locals = new Set<string>();
  constructor(private readonly tokens: Token[]) {}

  private get now(): Token {
    return this.tokens[this.i];
  }
  private is(s: string, ahead = 0): boolean {
    const t = this.tokens[this.i + ahead];
    return t !== undefined && t.t === "o" && t.s === s;
  }
  private word(s: string): boolean {
    if (this.now.t !== "w" || this.now.s !== s) return false;
    this.i += 1;
    return true;
  }
  private take(s: string): boolean {
    if (!this.is(s)) return false;
    this.i += 1;
    return true;
  }
  private need(s: string): void {
    if (!this.take(s)) this.fail(`“${s}” is missing`);
  }
  private fail(message: string, at = this.now.at): never {
    throw new MilkError(message, at);
  }
  private unknown(): never {
    const t = this.now;
    return this.fail(t.t === "e" ? "The equations end too early" : `“${t.s.slice(0, 30)}” isn’t something converted equations use`);
  }
  private deeper<T>(run: () => T): T {
    if ((this.depth += 1) > DEEPEST) this.fail("The equations are nested too deeply");
    const result = run();
    this.depth -= 1;
    return result;
  }

  whole(): Node {
    const list: Node[] = [];
    while (this.now.t !== "e") this.statement(list);
    return checked(seq(list));
  }

  /** A block or a single statement, as one node. */
  private body(): Node {
    const list: Node[] = [];
    this.statement(list);
    return seq(list);
  }

  private statement(out: Node[]): void {
    this.deeper(() => {
      if (this.take(";")) return;
      if (this.take("{")) {
        while (!this.take("}")) this.statement(out);
        return;
      }
      if (this.word("for")) {
        this.need("(");
        if (!this.is(";")) this.start(out);
        this.need(";");
        const test = this.is(";") ? num(1) : this.list();
        this.need(";");
        const after = this.is(")") ? null : this.list();
        this.need(")");
        out.push({ k: "while", test, body: this.body(), after });
        return;
      }
      if (this.word("while")) {
        this.need("(");
        const test = this.list();
        this.need(")");
        out.push({ k: "while", test, body: this.body(), after: null });
        return;
      }
      if (this.word("do")) {
        const body = this.body();
        if (!this.word("while")) this.fail("“while” is missing");
        this.need("(");
        out.push({ k: "while", test: null, body: { k: "seq", list: [body, this.list()] }, after: null });
        this.need(")");
        this.take(";");
        return;
      }
      if (this.word("if")) {
        this.need("(");
        const test = this.list();
        this.need(")");
        const yes = this.body();
        out.push({ k: "if", test, yes, no: this.word("else") ? this.body() : num(0) });
        return;
      }
      this.start(out);
      if (!this.is("}") && this.now.t !== "e") this.need(";");
    });
  }

  /** An expression, or `var b = 0, c`. */
  private start(out: Node[]): void {
    if (!this.word("var") && !this.word("let")) {
      out.push(this.list());
      return;
    }
    do {
      const t = this.now;
      if (t.t !== "w" || t.s === "a" || t.s === "Math") this.unknown();
      this.i += 1;
      this.locals.add(t.s);
      if (this.take("=")) out.push({ k: "set", op: null, to: { k: "var", name: `local ${t.s}` }, b: this.expression() });
    } while (this.take(","));
  }

  /** `a, b, c` */
  private list(): Node {
    const list = [this.expression()];
    while (this.take(",")) list.push(this.expression());
    return seq(list);
  }

  private expression(): Node {
    return this.deeper(() => {
      const left = this.binary(1);
      if (this.take("?")) {
        const yes = this.expression();
        this.need(":");
        return { k: "if", test: left, yes, no: this.expression() };
      }
      const op = this.now.t === "o" && Object.hasOwn(ASSIGN, this.now.s) ? ASSIGN[this.now.s] : undefined;
      if (op === undefined) return left;
      if (left.k !== "var" && left.k !== "mem") this.fail("Only variables can be written with “=”");
      this.i += 1;
      const value = this.expression();
      if (op === "fmod") return { k: "set", op: null, to: left, b: { k: "call", f: "fmod", args: [left, value] } };
      return { k: "set", op, to: left, b: value };
    });
  }

  private binary(level: number): Node {
    if (level >= TIGHTEST) return this.unary();
    let left = this.binary(level + 1);
    for (;;) {
      const t = this.now;
      if (t.t !== "o" || LEVELS[t.s] !== level) return left;
      this.i += 1;
      const right = this.binary(level + 1);
      if (t.s === "%") left = { k: "call", f: "fmod", args: [left, right] };
      else left = { k: "bin", op: (t.s.length === 3 ? t.s.slice(0, 2) : t.s) as Binary, a: left, b: right };
    }
  }

  private unary(): Node {
    return this.deeper(() => {
      if (this.take("+")) return this.unary();
      if (this.take("-")) {
        const a = this.unary();
        return a.k === "num" ? num(-a.v) : { k: "neg", a };
      }
      if (this.take("!")) return { k: "not", a: this.unary() };
      const before = this.is("++") || this.is("--");
      if (!before) return this.after(this.primary());
      const op = this.now.s === "++" ? "+" : "-";
      this.i += 1;
      const to = this.primary();
      if (to.k !== "var" && to.k !== "mem") this.fail("Only variables can be counted up");
      return { k: "set", op, to, b: num(1) };
    });
  }

  /** `x++` gives what x was. */
  private after(node: Node): Node {
    if (!this.is("++") && !this.is("--")) return node;
    if (node.k !== "var" && node.k !== "mem") this.fail("Only variables can be counted up");
    const up = this.now.s === "++";
    this.i += 1;
    return { k: "bin", op: up ? "-" : "+", a: { k: "set", op: up ? "+" : "-", to: node, b: num(1) }, b: num(1) };
  }

  private primary(): Node {
    const t = this.now;
    if (t.t === "n") {
      this.i += 1;
      return num(t.v);
    }
    if (this.take("(")) {
      const inner = this.list();
      this.need(")");
      return inner;
    }
    if (t.t !== "w") return this.unknown();
    this.i += 1;
    if (t.s === "a") return this.member();
    let name = t.s;
    if (name === "Math") {
      this.need(".");
      name = `Math.${this.now.s}`;
      this.i += 1;
    }
    if (this.take("(")) return this.call(name, t.at);
    if (Object.hasOwn(NUMBERS, name)) return num(NUMBERS[name]);
    if (this.locals.has(name)) return { k: "var", name: `local ${name}` };
    return this.fail(`“${name.slice(0, 30)}” isn’t something converted equations use`, t.at);
  }

  /** `a.zoom`, `a["var"]`, `a.megabuf[…]` */
  private member(): Node {
    let name: string;
    if (this.take("[")) {
      if (this.now.t !== "s") this.unknown();
      name = this.now.s;
      this.i += 1;
      this.need("]");
    } else {
      this.need(".");
      if (this.now.t !== "w") this.unknown();
      name = this.now.s;
      this.i += 1;
    }
    if (name === "megabuf" || name === "gmegabuf") {
      this.need("[");
      const at = this.list();
      this.need("]");
      return { k: "mem", shared: name === "gmegabuf", at };
    }
    if (this.is("[") || this.is(".") || this.is("(")) this.unknown();
    return { k: "var", name };
  }

  private call(name: string, at: number): Node {
    const args: Node[] = [];
    if (!this.is(")"))
      do args.push(this.expression());
      while (this.take(","));
    this.need(")");
    const count = (n: number) => {
      if (args.length !== n) this.fail(`${name}() takes ${n} ${n === 1 ? "value" : "values"}, not ${args.length}`, at);
    };
    if (name === "Math.random") return { k: "call", f: "random", args: [num(1)] };
    if ((name === "Math.min" || name === "Math.max") && args.length > 0) return args.reduce((a, b) => ({ k: "call", f: name === "Math.min" ? "min" : "max", args: [a, b] }));
    if (name === "Math.round") {
      count(1);
      return { k: "call", f: "floor", args: [{ k: "bin", op: "+", a: args[0], b: num(0.5) }] };
    }
    if (name === "ifcond") {
      count(3);
      return { k: "if", test: args[0], yes: args[1], no: args[2] };
    }
    if (Object.hasOwn(SIGNS, name)) {
      count(2);
      return { k: "bin", op: SIGNS[name], a: args[0], b: args[1] };
    }
    if (!Object.hasOwn(NAMES, name)) this.fail(`There is no function ${name.slice(0, 30)}() in converted equations`, at);
    const f = NAMES[name];
    count(FUNCTIONS[f]);
    return { k: "call", f, args };
  }
}

/** Throws MilkError. */
export function parseScript(text: string): Node {
  return new Parser(tokenize(text)).whole();
}
