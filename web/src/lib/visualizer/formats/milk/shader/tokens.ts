/**
 * Shader text → words and signs, with comments gone and macros written out. The text is a stranger's: macros that write
 * out into millions of words end with an error, not with a page that stands still.
 */

/** The shader can't be translated. `line` counts from 1 in the shader's text. */
export class ShaderTextError extends Error {
  constructor(
    message: string,
    readonly line: number,
  ) {
    super(message);
    this.name = "ShaderTextError";
  }
}

export interface Token {
  /** "n" number, "w" word, "o" sign, "e" the end. */
  t: "n" | "w" | "o" | "e";
  s: string;
  line: number;
}

export const MOST_TOKENS = 60_000;
/** Also words that are written out and then thrown away take time. */
const MOST_WORK = 2_000_000;
const DEEPEST_MACRO = 40;

const TOKEN = /\s+|(0x[0-9a-f]+|(?:\d+\.(?![xyzwrgba]{1,4}\b)\d*|\d+|\.\d+)(?:e[+-]?\d+)?)([fhlu]*)|([a-z_]\w*)|(<<=|>>=|[-+*/%&|^=!<>]=|\+\+|--|&&|\|\||<<|>>|##|[-+*/%&|^~=!<>?:;,.()[\]{}#])|"[^"\n]*"/giy;

function lex(text: string, line: number, out: Token[]): void {
  TOKEN.lastIndex = 0;
  let at = 0;
  while (at < text.length) {
    const m = TOKEN.exec(text);
    if (!m) throw new ShaderTextError(`“${text[at]}” doesn’t belong into a shader`, line);
    if (m[1] !== undefined) out.push({ t: "n", s: m[1] + (/[fh]/i.test(m[2]) && !/[.ex]/i.test(m[1]) ? ".0" : ""), line });
    else if (m[3] !== undefined) out.push({ t: "w", s: m[3], line });
    else if (m[4] !== undefined) out.push({ t: "o", s: m[4], line });
    at = TOKEN.lastIndex;
  }
}

/** Comments become a space; the line breaks in them stay, so lines still count. */
const withoutComments = (text: string): string => text.replace(/\/\/[^\n]*|\/\*[^]*?(?:\*\/|$)/g, (c) => c.replace(/[^\n]+/g, " "));

interface Macro {
  params: string[] | null;
  body: Token[];
}

class Preprocessor {
  private readonly macros = new Map<string, Macro>();
  private readonly out: Token[] = [];
  /** One entry per open #if: is this branch read, was one read already. */
  private readonly open: { on: boolean; done: boolean }[] = [];
  private work = 0;

  private check(list: readonly Token[], line: number): void {
    this.work += 1;
    if (list.length > MOST_TOKENS || this.work > MOST_WORK) throw new ShaderTextError("The shader is too long when its macros are written out", line);
  }

  run(text: string): Token[] {
    const lines = withoutComments(text.replace(/\r\n?/g, "\n")).split("\n");
    let waiting: Token[] = [];
    for (let i = 0; i < lines.length; i += 1) {
      const first = i;
      let line = lines[i];
      while (/\\\s*$/.test(line) && i + 1 < lines.length) line = `${line.replace(/\\\s*$/, " ")}${lines[(i += 1)]}`;
      if (/^\s*#/.test(line)) {
        this.expand(waiting, 0, this.out);
        waiting = [];
        this.directive(line.replace(/^\s*#\s*/, ""), first + 1);
      } else if (this.reading) lex(line, first + 1, waiting);
      if (waiting.length > MOST_TOKENS) throw new ShaderTextError("The shader is too long", first + 1);
    }
    this.expand(waiting, 0, this.out);
    this.out.push({ t: "e", s: "", line: lines.length });
    return this.out;
  }

  private get reading(): boolean {
    return this.open.every((o) => o.on);
  }

  private directive(text: string, line: number): void {
    const [, name = "", rest = ""] = /^(\w*)\s*(.*)$/.exec(text) ?? [];
    const { open } = this;
    const last = open[open.length - 1];
    switch (name.toLowerCase()) {
      case "if":
      case "ifdef":
      case "ifndef": {
        const yes = this.reading && (name === "if" ? this.condition(rest, line) : this.macros.has(rest.trim()) === (name === "ifdef"));
        open.push({ on: yes, done: yes });
        return;
      }
      case "elif":
      case "else":
        if (!last) throw new ShaderTextError(`#${name} without #if`, line);
        last.on = !last.done && (name === "else" || this.condition(rest, line));
        last.done ||= last.on;
        return;
      case "endif":
        open.pop();
        return;
    }
    if (!this.reading) return;
    if (name === "undef") this.macros.delete(rest.trim());
    else if (name === "define") {
      const found = /^([A-Za-z_]\w*)(\(([^)]*)\))?(.*)$/.exec(rest);
      if (!found) throw new ShaderTextError("#define without a name", line);
      const body: Token[] = [];
      lex(found[4], line, body);
      this.macros.set(found[1], { params: found[2] === undefined ? null : found[3].split(",").map((p) => p.trim()).filter(Boolean), body });
    } else if (name === "error") throw new ShaderTextError(`#error ${rest.slice(0, 60)}`, line);
    else if (name === "include") throw new ShaderTextError("#include isn’t possible", line);
    // #pragma, #line: nothing to do.
  }

  /** The value of `#if …`: whole numbers and the usual signs. */
  private condition(text: string, line: number): boolean {
    const raw: Token[] = [];
    lex(text.replace(/\bdefined\s*\(?\s*(\w+)\s*\)?/g, (_, name: string) => (this.macros.has(name) ? "1" : "0")), line, raw);
    const list: Token[] = [];
    this.expand(raw, 0, list);
    let i = 0;
    let depth = 0;
    const LEVEL: Record<string, number> = { "||": 1, "&&": 2, "==": 3, "!=": 3, "<": 4, ">": 4, "<=": 4, ">=": 4, "+": 5, "-": 5, "*": 6, "/": 6, "%": 6 };
    const one = (): number => {
      if ((depth += 1) > 100) throw new ShaderTextError("#if can’t be read", line);
      const t = list[i];
      i += 1;
      let value = 0;
      if (t?.t === "n") value = Number(t.s);
      else if (t?.s === "!") value = one() ? 0 : 1;
      else if (t?.s === "-") value = -one();
      else if (t?.s === "(") {
        value = many(1);
        i += 1;
      } else if (t?.t !== "w") throw new ShaderTextError("#if can’t be read", line);
      depth -= 1;
      return value;
    };
    const many = (level: number): number => {
      let a = one();
      for (;;) {
        const op = list[i]?.s ?? "";
        const own = LEVEL[op] ?? 0;
        if (own < level) return a;
        i += 1;
        const b = many(own + 1);
        a = Number(op === "||" ? a || b : op === "&&" ? a && b : op === "==" ? a === b : op === "!=" ? a !== b : op === "<" ? a < b : op === ">" ? a > b : op === "<=" ? a <= b : op === ">=" ? a >= b : op === "+" ? a + b : op === "-" ? a - b : op === "*" ? a * b : op === "/" ? a / b : a % b);
      }
    };
    return many(1) !== 0;
  }

  /** Writes macros out. `hidden`: macros that are being written out right now stand for themselves. */
  private expand(list: readonly Token[], depth: number, out: Token[], hidden: ReadonlySet<string> = NOTHING): void {
    for (let i = 0; i < list.length; i += 1) {
      const token = list[i];
      const macro = token.t === "w" && !hidden.has(token.s) ? this.macros.get(token.s) : undefined;
      if (!macro || depth > DEEPEST_MACRO || (macro.params && list[i + 1]?.s !== "(")) {
        out.push(token);
        this.check(out, token.line);
        continue;
      }
      const inside = new Set(hidden).add(token.s);
      let body = macro.body;
      if (macro.params) {
        const args: Token[][] = [[]];
        let open = 0;
        i += 1;
        for (; ; i += 1) {
          const t = list[i];
          if (!t) throw new ShaderTextError(`“)” is missing after ${token.s}`, token.line);
          if (t.s === "(" || t.s === "[" || t.s === "{") {
            open += 1;
            if (open === 1) continue;
          } else if (t.s === ")" || t.s === "]" || t.s === "}") {
            open -= 1;
            if (open === 0) break;
          } else if (t.s === "," && open === 1) {
            args.push([]);
            continue;
          }
          args[args.length - 1].push(t);
        }
        if (args.length !== macro.params.length && !(macro.params.length === 0 && args[0].length === 0)) throw new ShaderTextError(`${token.s}() takes ${macro.params.length} values, not ${args.length}`, token.line);
        const written = args.map((arg) => {
          const own: Token[] = [];
          this.expand(arg, depth + 1, own, hidden);
          return own;
        });
        body = [];
        for (let k = 0; k < macro.body.length; k += 1) {
          const t = macro.body[k];
          const at = t.t === "w" ? macro.params.indexOf(t.s) : -1;
          if (at >= 0) for (const w of written[at]) body.push(w);
          else body.push(t);
          this.work += at >= 0 ? written[at].length : 0;
          this.check(body, token.line);
        }
      }
      if (body.some((t) => t.s === "##")) body = joined(body);
      this.expand(body.map((t) => ({ ...t, line: token.line })), depth + 1, out, inside);
    }
  }
}
const NOTHING: ReadonlySet<string> = new Set();

/** `a ## b` → `ab` */
function joined(list: Token[]): Token[] {
  const out: Token[] = [];
  for (let i = 0; i < list.length; i += 1) {
    const last = out[out.length - 1];
    if (list[i].s === "##" && last && list[i + 1]) out[out.length - 1] = { ...last, s: last.s + list[(i += 1)].s };
    else out.push(list[i]);
  }
  return out;
}

/** Throws ShaderTextError. */
export function shaderTokens(text: string): Token[] {
  return new Preprocessor().run(text);
}
