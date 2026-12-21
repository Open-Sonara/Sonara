/**
 * Runs equations: a tree becomes small functions that call each other and work on one array of numbers per pool. No text
 * is ever run as JavaScript. Three things keep a wrong or hostile preset harmless: a budget of steps per frame, buffers
 * that only take memory where they're written (and only so much), and results that are always finite numbers.
 */
import { type FunctionName, type Node, walk } from "./tree";

export type Run = () => number;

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
  private readonly blocks: { tree: Node; block: { run: Run; cost: number } }[] = [];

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
    const block = { run: (() => 0) as Run, cost: costOf(tree) };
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
    this.slots = new Float64Array(this.at.size + this.constants.size);
    for (const [value, at] of this.constants) this.slots[at] = value;
    const compiler = new Compiler(this.machine, this.buffer, this.slots, this.at, this.constants);
    for (const { tree, block } of this.blocks) block.run = compiler.fn(tree);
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
const MATH: Record<FunctionName, (a: number, b: number) => number> = {
  sin: Math.sin,
  cos: Math.cos,
  tan: Math.tan,
  asin: (a) => tame(Math.asin(a)),
  acos: (a) => tame(Math.acos(a)),
  atan: Math.atan,
  atan2: Math.atan2,
  sqr: (a) => a * a,
  sqrt: (a) => Math.sqrt(Math.abs(a)),
  invsqrt: (a) => (a === 0 ? 0 : 1 / Math.sqrt(Math.abs(a))),
  pow: (a, b) => tame(Math.pow(a, b)),
  exp: (a) => tame(Math.exp(a)),
  log: (a) => tame(Math.log(a)),
  log10: (a) => tame(Math.log10(a)),
  abs: Math.abs,
  sign: (a) => (a > 0 ? 1 : a < 0 ? -1 : 0),
  min: (a, b) => (a < b ? a : b),
  max: (a, b) => (a > b ? a : b),
  floor: Math.floor,
  ceil: Math.ceil,
  int: whole,
  sigmoid: (a, b) => {
    const t = 1 + Math.exp(-a * b);
    return t > NEAR ? 1 / t : 0;
  },
  fmod: (a, b) => (b === 0 ? 0 : a % b),
  mod: (a, b) => {
    const x = Math.floor(a);
    const y = Math.floor(b);
    return y === 0 ? 0 : x % y;
  },
  band: (a, b) => (Math.abs(a) > NEAR && Math.abs(b) > NEAR ? 1 : 0),
  bor: (a, b) => (Math.abs(a) > NEAR || Math.abs(b) > NEAR ? 1 : 0),
  bnot: (a) => (Math.abs(a) < NEAR ? 1 : 0),
  equal: (a, b) => (Math.abs(a - b) < NEAR ? 1 : 0),
  above: (a, b) => (a > b ? 1 : 0),
  below: (a, b) => (a < b ? 1 : 0),
  freembuf: (a) => a,
  // These need the machine; the compiler has its own functions for them.
  rand: () => 0,
  random: () => 0,
  memcpy: () => 0,
  memset: () => 0,
};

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
export { MATH, tame };

/**
 * Tree → functions. Variables and constants stand in the same array, so most operations read two places of it directly
 * instead of calling two functions: that is what makes per-vertex equations fast enough.
 */
class Compiler {
  constructor(
    private readonly machine: Machine,
    private readonly buffer: MemoryBuffer,
    private readonly s: Float64Array,
    private readonly at: ReadonlyMap<string, number>,
    private readonly constants: ReadonlyMap<number, number>,
  ) {}

  /** The place of something that just stands in the array, or −1. */
  private leaf(node: Node): number {
    if (node.k === "num") return this.constants.get(node.v)!;
    if (node.k === "var" && !REGISTER.test(node.name)) return this.at.get(node.name)!;
    return -1;
  }

  fn(node: Node): Run {
    const { s, machine } = this;
    const leaf = this.leaf(node);
    if (leaf >= 0) return () => s[leaf];
    switch (node.k) {
      case "num":
        return () => node.v;
      case "var": {
        const { registers } = machine;
        const i = Number(node.name.slice(3));
        return () => registers[i];
      }
      case "mem": {
        const buffer = node.shared ? machine.shared : this.buffer;
        const at = this.fn(node.at);
        return () => buffer.get(at());
      }
      case "neg": {
        const i = this.leaf(node.a);
        if (i >= 0) return () => -s[i];
        const a = this.fn(node.a);
        return () => -a();
      }
      case "not": {
        const a = this.test(node.a);
        return () => (a() ? 0 : 1);
      }
      case "bin":
        return this.binary(node);
      case "set":
        return this.write(node.to, node.op, this.fn(node.b), this.leaf(node.b));
      case "if": {
        const test = this.test(node.test);
        const yes = this.fn(node.yes);
        const no = this.fn(node.no);
        return () => (test() ? yes() : no());
      }
      case "seq": {
        const list = node.list.map((n) => this.fn(n));
        const last = list.length - 1;
        if (last < 0) return () => 0;
        if (last === 1) {
          const [a, b] = list;
          return () => (a(), b());
        }
        const all = list.slice(0, last);
        const end = list[last];
        return () => {
          for (let i = 0; i < last; i += 1) all[i]();
          return end();
        };
      }
      case "loop": {
        const count = this.fn(node.count);
        const body = this.fn(node.body);
        const cost = costOf(node.body) + 2;
        return () => {
          let n = Math.min(MOST_ROUNDS, Math.floor(count() + NEAR));
          let value = 0;
          for (; n > 0 && machine.left > 0; n -= 1) {
            machine.left -= cost;
            value = body();
          }
          return value;
        };
      }
      case "while": {
        const test = node.test ? this.test(node.test) : null;
        const body = this.fn(node.body);
        const after = node.after ? this.fn(node.after) : null;
        const cost = costOf(node.body) + (node.test ? costOf(node.test) : 0) + (node.after ? costOf(node.after) : 0) + 2;
        return () => {
          for (let n = 0; n < MOST_ROUNDS && machine.left > 0; n += 1) {
            machine.left -= cost;
            if (test && !test()) break;
            const value = body();
            if (!test && Math.abs(value) < NEAR) break;
            after?.();
          }
          return 0;
        };
      }
      case "call":
        return this.call(node.f, node.args);
    }
  }

  /** A yes or no, without the detour over 1 and 0. */
  private test(node: Node): () => boolean {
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
        const i = this.leaf(compare.a);
        const j = this.leaf(compare.b);
        if (i >= 0 && j >= 0) {
          if (op === ">") return () => s[i] > s[j];
          if (op === "<") return () => s[i] < s[j];
        }
        const a = this.fn(compare.a);
        const b = this.fn(compare.b);
        if (op === ">") return () => a() > b();
        if (op === "<") return () => a() < b();
        if (op === ">=") return () => a() >= b();
        if (op === "<=") return () => a() <= b();
        if (op === "==") return () => Math.abs(a() - b()) < NEAR;
        return () => !(Math.abs(a() - b()) < NEAR);
      }
    }
    if (node.k === "not") {
      const a = this.test(node.a);
      return () => !a();
    }
    const a = this.fn(node);
    return () => Math.abs(a()) > NEAR;
  }

  private binary(node: Node & { k: "bin" }): Run {
    const { s } = this;
    const { op } = node;
    if (op === "&&" || op === "||" || op === "<" || op === ">" || op === "<=" || op === ">=" || op === "==" || op === "!=") {
      const test = this.test(node);
      return () => (test() ? 1 : 0);
    }
    const i = this.leaf(node.a);
    const j = this.leaf(node.b);
    const a = i < 0 ? this.fn(node.a) : null;
    const b = j < 0 ? this.fn(node.b) : null;
    if (op === "+") {
      if (a) return b ? () => a() + b() : () => a() + s[j];
      return b ? () => s[i] + b() : () => s[i] + s[j];
    }
    if (op === "-") {
      if (a) return b ? () => a() - b() : () => a() - s[j];
      return b ? () => s[i] - b() : () => s[i] - s[j];
    }
    if (op === "*") {
      if (a) return b ? () => a() * b() : () => a() * s[j];
      return b ? () => s[i] * b() : () => s[i] * s[j];
    }
    const first = a ?? (() => s[i]);
    const second = b ?? (() => s[j]);
    if (op === "/")
      return () => {
        const x = first();
        const y = second();
        return y === 0 ? 0 : x / y;
      };
    return () => calculate(op, first(), second());
  }

  /** Writes a variable or an entry of a buffer; `op` changes what's there. */
  private write(to: Node, op: string | null, value: Run, from = -1): Run {
    const { s, machine } = this;
    switch (to.k) {
      case "var": {
        const array = REGISTER.test(to.name) ? machine.registers : s;
        const i = array === s ? this.at.get(to.name)! : Number(to.name.slice(3));
        if (op === null) {
          if (from >= 0) return () => (array[i] = s[from]);
          return () => {
            const x = value();
            return (array[i] = x - x === 0 ? x : 0);
          };
        }
        if (op === "+")
          return () => {
            const x = array[i] + value();
            return (array[i] = x - x === 0 ? x : 0);
          };
        return () => (array[i] = tame(calculate(op, array[i], value())));
      }
      case "mem": {
        const buffer = to.shared ? machine.shared : this.buffer;
        const at = this.fn(to.at);
        return () => {
          const i = at();
          const x = tame(op === null ? value() : calculate(op, buffer.get(i), value()));
          buffer.set(i, x);
          return x;
        };
      }
      case "if": {
        const test = this.test(to.test);
        const yes = this.write(to.yes, op, value);
        const no = this.write(to.no, op, value);
        return () => (test() ? yes() : no());
      }
      case "seq": {
        const before = to.list.slice(0, -1).map((n) => this.fn(n));
        const last = this.write(to.list[to.list.length - 1], op, value);
        return () => {
          for (const run of before) run();
          return last();
        };
      }
      case "set": {
        const first = this.fn(to);
        const then = this.write(to.to, op, value);
        return () => (first(), then());
      }
      default:
        return value;
    }
  }

  private call(f: FunctionName, args: Node[]): Run {
    const { s, machine, buffer } = this;
    const a = this.fn(args[0]);
    const i = this.leaf(args[0]);
    switch (f) {
      case "rand":
        return () => Math.floor(machine.random() * Math.max(1, Math.floor(a())));
      case "random":
        return () => machine.random() * Math.max(1, a());
      case "memset": {
        const value = this.fn(args[1]);
        const count = this.fn(args[2]);
        return () => {
          const at = a();
          const x = tame(value());
          const n = Math.min(MOST_ROUNDS, Math.floor(count()));
          for (let k = 0; k < n && machine.left > 0; k += 1) {
            machine.left -= 3;
            buffer.set(at + k, x);
          }
          return at;
        };
      }
      case "memcpy": {
        const source = this.fn(args[1]);
        const count = this.fn(args[2]);
        return () => {
          const to = a();
          const from = source();
          const n = Math.min(MOST_ROUNDS, Math.floor(count()));
          const back = from < to;
          for (let k = 0; k < n && machine.left > 0; k += 1) {
            machine.left -= 5;
            const at = back ? n - 1 - k : k;
            buffer.set(to + at, buffer.get(from + at));
          }
          return to;
        };
      }
      // The two most used ones, without a call through the table.
      case "sin":
        return i >= 0 ? () => Math.sin(s[i]) : () => Math.sin(a());
      case "cos":
        return i >= 0 ? () => Math.cos(s[i]) : () => Math.cos(a());
      case "sqr":
        return () => {
          const x = a();
          return x * x;
        };
    }
    const math = MATH[f];
    if (args.length === 1) return () => math(a(), 0);
    const b = this.fn(args[1]);
    return () => math(a(), b());
  }
}
