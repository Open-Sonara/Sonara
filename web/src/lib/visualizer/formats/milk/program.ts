/**
 * Runs equations: a tree becomes small functions that call each other and work on one array of numbers per pool. No text
 * is ever run as JavaScript. Three things keep a wrong or hostile preset harmless: a budget of steps per frame, buffers
 * that only take memory where they're written (and only so much), and results that are always finite numbers.
 */
import { type Binary, children, type FunctionName, type Node, walk } from "./tree";

/** Steps all equations of a preset may take in one frame. A step is about 2 nanoseconds on a desktop. */
export const FRAME_BUDGET = 3_000_000;
/** Rounds one `loop` or `while` may do. */
const MOST_ROUNDS = 1_048_576;
const BUFFER_ENTRIES = 8_388_608;
const PAGE = 8192;
/** Pages of all buffers of a preset together: 32 MB. */
const MOST_PAGES = 512;
/** What counts as the same number, and as "no". */
const NEAR = 1e-5;

/** What all blocks of one preset share. */
export class Machine {
  /** Steps left in this frame. */
  left = FRAME_BUDGET;
  pages = 0;
  /** reg00–reg99 */
  readonly registers = new Float64Array(100);
  readonly shared: MemoryBuffer;
  private state: number;

  /** `seed`: the same number gives the same picture, on every device. */
  constructor(seed: number) {
    this.state = (Math.floor(seed * 4294967296) ^ 0x9e3779b9) >>> 0 || 1;
    this.shared = new MemoryBuffer(this);
  }

  /** 0 up to 1. */
  random(): number {
    let x = this.state;
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    this.state = x >>> 0;
    return this.state / 4294967296;
  }
}

/** megabuf / gmegabuf: eight million numbers, of which only the written pages exist. */
export class MemoryBuffer {
  private readonly pages: (Float64Array | undefined)[] = [];
  constructor(private readonly machine: Machine) {}

  get(index: number): number {
    // The language rounds towards zero, with a little help for 2.9999999.
    const i = Math.floor(index + NEAR);
    if (!(i >= 0 && i < BUFFER_ENTRIES)) return 0;
    const page = this.pages[Math.floor(i / PAGE)];
    return page ? page[i % PAGE] : 0;
  }

  set(index: number, value: number): void {
    const i = Math.floor(index + NEAR);
    if (!(i >= 0 && i < BUFFER_ENTRIES)) return;
    const at = Math.floor(i / PAGE);
    let page = this.pages[at];
    if (!page) {
      if (value === 0 || this.machine.pages >= MOST_PAGES) return;
      this.machine.pages += 1;
      page = this.pages[at] = new Float64Array(PAGE);
    }
    page[i % PAGE] = value;
  }
}

/** A block of equations, ready to run. */
export interface Block {
  /** Steps of one run without loops. */
  readonly cost: number;
  /** Names it reads or writes. */
  readonly names: ReadonlySet<string>;
  readonly tree: Node;
  /** Runs it once, if the frame's budget still allows it. */
  run(): void;
}

const REGISTER = /^reg(\d\d)$/;
export const Q_COUNT = 32;
export const T_COUNT = 8;
/** Where q1 and t1 stand in every pool. */
export const Q_AT = 0;
export const T_AT = 32;

/**
 * Variables that blocks share (what a preset's init and per-frame equations have in common, for instance). Add blocks,
 * then `ready()`, then run.
 */
export class Pool {
  slots = new Float64Array(0);
  readonly buffer: MemoryBuffer;
  private readonly at = new Map<string, number>();
  private readonly constants = new Map<number, number>();
  private readonly blocks: { tree: Node; block: { run: () => void; cost: number } }[] = [];

  constructor(
    readonly machine: Machine,
    known: readonly string[] = [],
  ) {
    this.buffer = new MemoryBuffer(machine);
    for (let i = 1; i <= Q_COUNT; i += 1) this.at.set(`q${i}`, Q_AT + i - 1);
    for (let i = 1; i <= T_COUNT; i += 1) this.at.set(`t${i}`, T_AT + i - 1);
    for (const name of known) this.slot(name);
  }

  /** The place of a variable; made when it's new (only before `ready`). */
  slot(name: string): number {
    let at = this.at.get(name);
    if (at === undefined) this.at.set(name, (at = this.at.size));
    return at;
  }
  has(name: string): boolean {
    return this.at.has(name);
  }

  add(tree: Node): Block {
    const names = new Set<string>();
    walk(tree, (node) => {
      if (node.k !== "var") return;
      names.add(node.name);
      if (!REGISTER.test(node.name)) this.slot(node.name);
    });
    const block = { run: (): void => {}, cost: costOf(tree) };
    this.blocks.push({ tree, block });
    const { machine } = this;
    return {
      cost: block.cost,
      names,
      tree,
      run: () => {
        if (machine.left <= 0) return;
        machine.left -= block.cost;
        block.run();
      },
    };
  }

  /** Makes room for everything and turns the trees into functions. */
  ready(): this {
    for (const { tree } of this.blocks)
      walk(tree, (node) => {
        if (node.k === "num" && !this.constants.has(node.v)) this.constants.set(node.v, this.at.size + this.constants.size);
      });
    // A first round only counts the places that operations need; the functions of the second keep the array.
    const count = new Compiler(this.machine, this.buffer, this.slots, this.at, this.constants);
    for (const { tree } of this.blocks) count.block(tree);
    this.slots = new Float64Array(count.end);
    for (const [value, at] of this.constants) this.slots[at] = value;
    const compiler = new Compiler(this.machine, this.buffer, this.slots, this.at, this.constants);
    for (const { tree, block } of this.blocks) block.run = compiler.block(tree);
    return this;
  }
}

/** Steps of one run: one per operation, more for the slow ones. A loop pays for its rounds while it runs. */
export function costOf(tree: Node): number {
  let cost = 0;
  walk(tree, (node) => {
    cost += node.k === "call" ? (SLOW.has(node.f) ? 6 : 2) : node.k === "mem" ? 4 : node.k === "bin" && node.op === "^" ? 8 : 1;
  });
  return cost;
}
const SLOW = new Set<FunctionName>(["sin", "cos", "tan", "asin", "acos", "atan", "atan2", "pow", "exp", "log", "log10", "sigmoid"]);

/** Infinity and "not a number" would spread through every variable they touch. */
const tame = (x: number): number => (x - x === 0 ? x : 0);

const whole = Math.trunc;

/** For everything where being fast doesn't matter as much as for + − × ÷. */
export function calculate(op: string, a: number, b: number): number {
  switch (op) {
    case "+":
      return a + b;
    case "-":
      return a - b;
    case "*":
      return a * b;
    case "/":
      return b === 0 ? 0 : a / b;
    case "%": {
      const y = whole(b);
      return y === 0 ? 0 : whole(a) % y;
    }
    case "^":
      return tame(Math.pow(a, b));
    case "|":
      return whole(a) | whole(b);
    case "&":
      return whole(a) & whole(b);
    case "==":
      return Math.abs(a - b) < NEAR ? 1 : 0;
    case "!=":
      return Math.abs(a - b) < NEAR ? 0 : 1;
    case "<":
      return a < b ? 1 : 0;
    case ">":
      return a > b ? 1 : 0;
    case "<=":
      return a <= b ? 1 : 0;
    default:
      return a >= b ? 1 : 0;
  }
}
export { tame };

/** A piece of work that leaves its value in the array. */
type Step = () => void;
type Test = () => boolean;
/** Once `run` (if there is one) has run, the value stands at `at`. */
interface Part {
  readonly run: Step | null;
  readonly at: number;
}
const NOTHING: Step = () => {};
const both = (a: Step | null, b: Step | null): Step | null =>
  a && b
    ? () => {
        a();
        b();
      }
    : (a ?? b);

/**
 * One function per function of the language, each with a call of its own: a call shared by all of them would see every
 * function, and the numbers would then be wrapped into objects on the way (garbage, every frame).
 */
type One = (s: Float64Array, o: number, i: number, before: Step) => Step;
type Two = (s: Float64Array, o: number, i: number, j: number, before: Step) => Step;
const ONE: Partial<Record<FunctionName, One>> = {
  sin: (s, o, i, before) => () => {
    before();
    s[o] = Math.sin(s[i]);
  },
  cos: (s, o, i, before) => () => {
    before();
    s[o] = Math.cos(s[i]);
  },
  tan: (s, o, i, before) => () => {
    before();
    s[o] = Math.tan(s[i]);
  },
  asin: (s, o, i, before) => () => {
    before();
    s[o] = tame(Math.asin(s[i]));
  },
  acos: (s, o, i, before) => () => {
    before();
    s[o] = tame(Math.acos(s[i]));
  },
  atan: (s, o, i, before) => () => {
    before();
    s[o] = Math.atan(s[i]);
  },
  sqr: (s, o, i, before) => () => {
    before();
    s[o] = s[i] * s[i];
  },
  sqrt: (s, o, i, before) => () => {
    before();
    s[o] = Math.sqrt(Math.abs(s[i]));
  },
  invsqrt: (s, o, i, before) => () => {
    before();
    const x = s[i];
    s[o] = x === 0 ? 0 : 1 / Math.sqrt(Math.abs(x));
  },
  exp: (s, o, i, before) => () => {
    before();
    s[o] = tame(Math.exp(s[i]));
  },
  log: (s, o, i, before) => () => {
    before();
    s[o] = tame(Math.log(s[i]));
  },
  log10: (s, o, i, before) => () => {
    before();
    s[o] = tame(Math.log10(s[i]));
  },
  abs: (s, o, i, before) => () => {
    before();
    s[o] = Math.abs(s[i]);
  },
  sign: (s, o, i, before) => () => {
    before();
    const x = s[i];
    s[o] = x > 0 ? 1 : x < 0 ? -1 : 0;
  },
  floor: (s, o, i, before) => () => {
    before();
    s[o] = Math.floor(s[i]);
  },
  ceil: (s, o, i, before) => () => {
    before();
    s[o] = Math.ceil(s[i]);
  },
  int: (s, o, i, before) => () => {
    before();
    s[o] = Math.trunc(s[i]);
  },
  bnot: (s, o, i, before) => () => {
    before();
    s[o] = Math.abs(s[i]) < NEAR ? 1 : 0;
  },
  freembuf: (s, o, i, before) => () => {
    before();
    s[o] = s[i];
  },
};
const TWO: Partial<Record<FunctionName | Binary, Two>> = {
  atan2: (s, o, i, j, before) => () => {
    before();
    s[o] = Math.atan2(s[i], s[j]);
  },
  pow: (s, o, i, j, before) => () => {
    before();
    s[o] = tame(Math.pow(s[i], s[j]));
  },
  "^": (s, o, i, j, before) => () => {
    before();
    s[o] = tame(Math.pow(s[i], s[j]));
  },
  min: (s, o, i, j, before) => () => {
    before();
    s[o] = s[i] < s[j] ? s[i] : s[j];
  },
  max: (s, o, i, j, before) => () => {
    before();
    s[o] = s[i] > s[j] ? s[i] : s[j];
  },
  sigmoid: (s, o, i, j, before) => () => {
    before();
    const t = 1 + Math.exp(-s[i] * s[j]);
    s[o] = t > NEAR ? 1 / t : 0;
  },
  fmod: (s, o, i, j, before) => () => {
    before();
    const y = s[j];
    s[o] = y === 0 ? 0 : s[i] % y;
  },
  mod: (s, o, i, j, before) => () => {
    before();
    const y = Math.floor(s[j]);
    s[o] = y === 0 ? 0 : Math.floor(s[i]) % y;
  },
  "%": (s, o, i, j, before) => () => {
    before();
    const y = whole(s[j]);
    s[o] = y === 0 ? 0 : whole(s[i]) % y;
  },
  "|": (s, o, i, j, before) => () => {
    before();
    s[o] = whole(s[i]) | whole(s[j]);
  },
  "&": (s, o, i, j, before) => () => {
    before();
    s[o] = whole(s[i]) & whole(s[j]);
  },
  band: (s, o, i, j, before) => () => {
    before();
    s[o] = Math.abs(s[i]) > NEAR && Math.abs(s[j]) > NEAR ? 1 : 0;
  },
  bor: (s, o, i, j, before) => () => {
    before();
    s[o] = Math.abs(s[i]) > NEAR || Math.abs(s[j]) > NEAR ? 1 : 0;
  },
  equal: (s, o, i, j, before) => () => {
    before();
    s[o] = Math.abs(s[i] - s[j]) < NEAR ? 1 : 0;
  },
  above: (s, o, i, j, before) => () => {
    before();
    s[o] = s[i] > s[j] ? 1 : 0;
  },
  below: (s, o, i, j, before) => () => {
    before();
    s[o] = s[i] < s[j] ? 1 : 0;
  },
};
const LOGIC = new Set<Binary>(["&&", "||", "<", ">", "<=", ">=", "==", "!="]);

/**
 * Tree → functions. Variables, constants and what lies between (one place for each operation) stand in the same array:
 * a function writes its result there instead of returning it, so no number is ever wrapped, and most operations read
 * two places of it directly instead of calling two functions. That makes per-vertex equations fast and leaves no garbage.
 */
class Compiler {
  /** The next free place. */
  end: number;
  /** A place that stays 0. */
  private readonly zero: number;
  private readonly vars: number;
  private readonly writing = new Map<Node, boolean>();

  constructor(
    private readonly machine: Machine,
    private readonly buffer: MemoryBuffer,
    private readonly s: Float64Array,
    private readonly at: ReadonlyMap<string, number>,
    private readonly constants: ReadonlyMap<number, number>,
  ) {
    this.vars = at.size;
    this.end = at.size + constants.size;
    this.zero = this.place();
  }

  block(tree: Node): Step {
    return this.part(tree).run ?? NOTHING;
  }

  private place(): number {
    return this.end++;
  }

  /** Whether running a node can change a variable or a buffer. */
  private writes(node: Node): boolean {
    let known = this.writing.get(node);
    if (known === undefined) {
      known = node.k === "set" || (node.k === "call" && (node.f === "memset" || node.f === "memcpy")) || children(node).some((n) => this.writes(n));
      this.writing.set(node, known);
    }
    return known;
  }

  /** A part whose value is a variable is read before what comes after it could change that variable. */
  private kept(part: Part, changed: boolean): Part {
    if (part.at >= this.vars || !changed) return part;
    const { s } = this;
    const from = part.at;
    const o = this.place();
    const before = part.run ?? NOTHING;
    return {
      run: () => {
        before();
        s[o] = s[from];
      },
      at: o,
    };
  }

  /** Parts that run one after the other, left to right. */
  private parts(nodes: readonly Node[]): Part[] {
    const list = nodes.map((n) => this.part(n));
    return list.map((p, k) => this.kept(p, nodes.slice(k + 1).some((n) => this.writes(n))));
  }

  private chain(parts: readonly Part[]): Step | null {
    const runs = parts.flatMap((p) => (p.run ? [p.run] : []));
    if (runs.length <= 2) return both(runs[0] ?? null, runs[1] ?? null);
    const n = runs.length;
    return () => {
      for (let k = 0; k < n; k += 1) runs[k]();
    };
  }

  private part(node: Node): Part {
    const { s, machine } = this;
    switch (node.k) {
      case "num":
        return { run: null, at: this.constants.get(node.v)! };
      case "var": {
        if (!REGISTER.test(node.name)) return { run: null, at: this.at.get(node.name)! };
        const { registers } = machine;
        const r = Number(node.name.slice(3));
        const o = this.place();
        return {
          run: () => {
            s[o] = registers[r];
          },
          at: o,
        };
      }
      case "mem": {
        const buffer = node.shared ? machine.shared : this.buffer;
        const index = this.part(node.at);
        const i = index.at;
        const before = index.run ?? NOTHING;
        const o = this.place();
        return {
          run: () => {
            before();
            s[o] = buffer.get(s[i]);
          },
          at: o,
        };
      }
      case "neg": {
        const a = this.part(node.a);
        const i = a.at;
        const before = a.run;
        const o = this.place();
        return {
          run: before
            ? () => {
                before();
                s[o] = -s[i];
              }
            : () => {
                s[o] = -s[i];
              },
          at: o,
        };
      }
      case "not": {
        const test = this.test(node.a);
        const o = this.place();
        return {
          run: () => {
            s[o] = test() ? 0 : 1;
          },
          at: o,
        };
      }
      case "bin":
        return this.binary(node);
      case "set": {
        const value = this.part(node.b);
        return this.write(node.to, node.op, value, this.writes(node.b));
      }
      case "if": {
        const test = this.test(node.test);
        return this.either(test, this.part(node.yes), this.part(node.no));
      }
      case "seq": {
        if (node.list.length === 0) return { run: null, at: this.zero };
        const list = node.list.map((n) => this.part(n));
        return { run: this.chain(list), at: list[list.length - 1].at };
      }
      case "loop": {
        const count = this.part(node.count);
        const body = this.part(node.body);
        const cost = costOf(node.body) + 2;
        const c = count.at;
        const b = body.at;
        const first = count.run ?? NOTHING;
        const each = body.run ?? NOTHING;
        const o = this.place();
        return {
          run: () => {
            first();
            let n = Math.min(MOST_ROUNDS, Math.floor(s[c] + NEAR));
            s[o] = 0;
            for (; n > 0 && machine.left > 0; n -= 1) {
              machine.left -= cost;
              each();
              s[o] = s[b];
            }
          },
          at: o,
        };
      }
      case "while": {
        const test = node.test ? this.test(node.test) : null;
        const body = this.part(node.body);
        const after = node.after ? this.part(node.after).run : null;
        const cost = costOf(node.body) + (node.test ? costOf(node.test) : 0) + (node.after ? costOf(node.after) : 0) + 2;
        const each = body.run ?? NOTHING;
        const then = after ?? NOTHING;
        const b = body.at;
        return {
          run: test
            ? () => {
                for (let n = 0; n < MOST_ROUNDS && machine.left > 0; n += 1) {
                  machine.left -= cost;
                  if (!test()) break;
                  each();
                  then();
                }
              }
            : () => {
                for (let n = 0; n < MOST_ROUNDS && machine.left > 0; n += 1) {
                  machine.left -= cost;
                  each();
                  if (Math.abs(s[b]) < NEAR) break;
                  then();
                }
              },
          at: this.zero,
        };
      }
      case "call":
        return this.call(node.f, node.args);
    }
  }

  private either(test: Test, yes: Part, no: Part): Part {
    const { s } = this;
    const y = yes.at;
    const n = no.at;
    const ifYes = yes.run ?? NOTHING;
    const ifNo = no.run ?? NOTHING;
    const o = this.place();
    return {
      run: () => {
        if (test()) {
          ifYes();
          s[o] = s[y];
        } else {
          ifNo();
          s[o] = s[n];
        }
      },
      at: o,
    };
  }

  /** A yes or no, without the detour over 1 and 0. */
  private test(node: Node): Test {
    const { s } = this;
    const compare = node.k === "bin" ? { op: node.op as string, a: node.a, b: node.b } : node.k === "call" && (node.f === "above" || node.f === "below" || node.f === "equal") ? { op: { above: ">", below: "<", equal: "==" }[node.f], a: node.args[0], b: node.args[1] } : null;
    if (compare) {
      const { op } = compare;
      if (op === "&&" || op === "||") {
        const a = this.test(compare.a);
        const b = this.test(compare.b);
        return op === "&&" ? () => a() && b() : () => a() || b();
      }
      if (["<", ">", "<=", ">=", "==", "!="].includes(op)) {
        const [a, b] = this.parts([compare.a, compare.b]);
        const i = a.at;
        const j = b.at;
        const before = both(a.run, b.run);
        if (!before) {
          if (op === ">") return () => s[i] > s[j];
          if (op === "<") return () => s[i] < s[j];
          if (op === ">=") return () => s[i] >= s[j];
          if (op === "<=") return () => s[i] <= s[j];
          if (op === "==") return () => Math.abs(s[i] - s[j]) < NEAR;
          return () => !(Math.abs(s[i] - s[j]) < NEAR);
        }
        if (op === ">") return () => (before(), s[i] > s[j]);
        if (op === "<") return () => (before(), s[i] < s[j]);
        if (op === ">=") return () => (before(), s[i] >= s[j]);
        if (op === "<=") return () => (before(), s[i] <= s[j]);
        if (op === "==") return () => (before(), Math.abs(s[i] - s[j]) < NEAR);
        return () => (before(), !(Math.abs(s[i] - s[j]) < NEAR));
      }
    }
    if (node.k === "not") {
      const a = this.test(node.a);
      return () => !a();
    }
    const a = this.part(node);
    const i = a.at;
    const before = a.run;
    return before ? () => (before(), Math.abs(s[i]) > NEAR) : () => Math.abs(s[i]) > NEAR;
  }

  private binary(node: Node & { k: "bin" }): Part {
    const { s } = this;
    if (LOGIC.has(node.op)) {
      const test = this.test(node);
      const o = this.place();
      return {
        run: () => {
          s[o] = test() ? 1 : 0;
        },
        at: o,
      };
    }
    const [a, b] = this.parts([node.a, node.b]);
    return this.arithmetic(node.op, a, b);
  }

  /** + − × ÷ with a function for each case, since they're most of all work; the rest through the table. */
  private arithmetic(op: Binary, a: Part, b: Part): Part {
    const { s } = this;
    const i = a.at;
    const j = b.at;
    const x = a.run;
    const y = b.run;
    const o = this.place();
    const run = (): Step => {
      if (op === "+") {
        if (x && y)
          return () => {
            x();
            y();
            s[o] = s[i] + s[j];
          };
        if (x)
          return () => {
            x();
            s[o] = s[i] + s[j];
          };
        if (y)
          return () => {
            y();
            s[o] = s[i] + s[j];
          };
        return () => {
          s[o] = s[i] + s[j];
        };
      }
      if (op === "-") {
        if (x && y)
          return () => {
            x();
            y();
            s[o] = s[i] - s[j];
          };
        if (x)
          return () => {
            x();
            s[o] = s[i] - s[j];
          };
        if (y)
          return () => {
            y();
            s[o] = s[i] - s[j];
          };
        return () => {
          s[o] = s[i] - s[j];
        };
      }
      if (op === "*") {
        if (x && y)
          return () => {
            x();
            y();
            s[o] = s[i] * s[j];
          };
        if (x)
          return () => {
            x();
            s[o] = s[i] * s[j];
          };
        if (y)
          return () => {
            y();
            s[o] = s[i] * s[j];
          };
        return () => {
          s[o] = s[i] * s[j];
        };
      }
      const before = both(x, y) ?? NOTHING;
      if (op === "/")
        return () => {
          before();
          const d = s[j];
          s[o] = d === 0 ? 0 : s[i] / d;
        };
      return TWO[op]!(s, o, i, j, before);
    };
    return { run: run(), at: o };
  }

  /** Writes a variable or an entry of a buffer; `op` changes what's there. `changes`: whether `value` writes, too. */
  private write(to: Node, op: Binary | null, value: Part, changes: boolean): Part {
    const { s, machine } = this;
    switch (to.k) {
      case "var": {
        const result = op === null ? value : this.arithmetic(op, this.kept(this.part(to), changes), value);
        const v = result.at;
        const before = result.run ?? NOTHING;
        if (REGISTER.test(to.name)) {
          const { registers } = machine;
          const r = Number(to.name.slice(3));
          const o = this.place();
          return {
            run: () => {
              before();
              const n = s[v];
              s[o] = registers[r] = n - n === 0 ? n : 0;
            },
            at: o,
          };
        }
        const i = this.at.get(to.name)!;
        if (!result.run)
          return {
            run: () => {
              s[i] = s[v];
            },
            at: i,
          };
        return {
          run: () => {
            before();
            const n = s[v];
            s[i] = n - n === 0 ? n : 0;
          },
          at: i,
        };
      }
      case "mem": {
        const buffer = to.shared ? machine.shared : this.buffer;
        const index = this.kept(this.part(to.at), changes);
        const i = index.at;
        const v = value.at;
        const before = both(index.run, value.run) ?? NOTHING;
        const o = this.place();
        if (op === null)
          return {
            run: () => {
              before();
              const x = tame(s[v]);
              buffer.set(s[i], x);
              s[o] = x;
            },
            at: o,
          };
        return {
          run: () => {
            before();
            const at = s[i];
            const x = tame(calculate(op, buffer.get(at), s[v]));
            buffer.set(at, x);
            s[o] = x;
          },
          at: o,
        };
      }
      case "if":
        return this.either(this.test(to.test), this.write(to.yes, op, value, changes), this.write(to.no, op, value, changes));
      case "seq": {
        const list = to.list.slice(0, -1).map((n) => this.part(n));
        const last = this.write(to.list[to.list.length - 1], op, value, changes);
        return { run: this.chain([...list, last]), at: last.at };
      }
      case "set": {
        const first = this.part(to);
        const then = this.write(to.to, op, value, changes);
        return { run: this.chain([first, then]), at: then.at };
      }
      default:
        return value;
    }
  }

  private call(f: FunctionName, args: Node[]): Part {
    const { s, machine, buffer } = this;
    if (f === "memset" || f === "memcpy") {
      const list = this.parts(args);
      const [a, b, c] = list.map((p) => p.at);
      const before = this.chain(list) ?? NOTHING;
      const o = this.place();
      if (f === "memset")
        return {
          run: () => {
            before();
            const at = s[a];
            const x = tame(s[b]);
            const n = Math.min(MOST_ROUNDS, Math.floor(s[c]));
            for (let k = 0; k < n && machine.left > 0; k += 1) {
              machine.left -= 3;
              buffer.set(at + k, x);
            }
            s[o] = at;
          },
          at: o,
        };
      return {
        run: () => {
          before();
          const to = s[a];
          const from = s[b];
          const n = Math.min(MOST_ROUNDS, Math.floor(s[c]));
          const back = from < to;
          for (let k = 0; k < n && machine.left > 0; k += 1) {
            machine.left -= 5;
            const at = back ? n - 1 - k : k;
            buffer.set(to + at, buffer.get(from + at));
          }
          s[o] = to;
        },
        at: o,
      };
    }
    const second = args[1];
    const [a, b] = second ? this.parts([args[0], second]) : [this.part(args[0]), { run: null, at: this.zero }];
    const i = a.at;
    const o = this.place();
    if (f === "rand" || f === "random") {
      const before = a.run ?? NOTHING;
      return {
        run:
          f === "rand"
            ? () => {
                before();
                s[o] = Math.floor(machine.random() * Math.max(1, Math.floor(s[i])));
              }
            : () => {
                before();
                s[o] = machine.random() * Math.max(1, s[i]);
              },
        at: o,
      };
    }
    const one = ONE[f];
    if (one) return { run: one(s, o, i, a.run ?? NOTHING), at: o };
    return { run: TWO[f]!(s, o, i, b.at, both(a.run, b.run) ?? NOTHING), at: o };
  }
}
