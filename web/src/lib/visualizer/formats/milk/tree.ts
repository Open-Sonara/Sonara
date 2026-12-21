/**
 * The tree both equation languages become (MilkDrop's own in eel.ts, the converted packs' in js.ts) and program.ts runs.
 */
export type Binary = "+" | "-" | "*" | "/" | "%" | "^" | "|" | "&" | "||" | "&&" | "==" | "!=" | "<" | ">" | "<=" | ">=";

export type Node =
  | { k: "num"; v: number }
  | { k: "var"; name: string }
  /** An entry of a buffer: one per block, or (`shared`) one for the whole preset. */
  | { k: "mem"; shared: boolean; at: Node }
  | { k: "neg" | "not"; a: Node }
  | { k: "bin"; op: Binary; a: Node; b: Node }
  /** `op` null = plain assignment. `to` is something that can be written. */
  | { k: "set"; op: Binary | null; to: Node; b: Node }
  | { k: "if"; test: Node; yes: Node; no: Node }
  | { k: "seq"; list: Node[] }
  | { k: "loop"; count: Node; body: Node }
  /** Runs `body` while `test` holds; `after` runs at the end of each round. Without `test`, `body` is the test (EEL's `while`). */
  | { k: "while"; test: Node | null; body: Node; after: Node | null }
  | { k: "call"; f: FunctionName; args: Node[] };

/** Functions with plain values in and out: name → number of values. */
export const FUNCTIONS = {
  sin: 1,
  cos: 1,
  tan: 1,
  asin: 1,
  acos: 1,
  atan: 1,
  atan2: 2,
  sqr: 1,
  sqrt: 1,
  invsqrt: 1,
  pow: 2,
  exp: 1,
  log: 1,
  log10: 1,
  abs: 1,
  sign: 1,
  min: 2,
  max: 2,
  floor: 1,
  ceil: 1,
  int: 1,
  rand: 1,
  /** A fraction between 0 and its value (the converted packs' `rand`). */
  random: 1,
  sigmoid: 2,
  /** The remainder as a fraction, with the first value's sign. */
  fmod: 2,
  /** The remainder of whole numbers, with the second value's sign. */
  mod: 2,
  band: 2,
  bor: 2,
  bnot: 1,
  equal: 2,
  above: 2,
  below: 2,
  memcpy: 3,
  memset: 3,
  freembuf: 1,
} as const;
export type FunctionName = keyof typeof FUNCTIONS;

/** The text can't be read. `at`: where in it. */
export class MilkError extends Error {
  constructor(
    message: string,
    readonly at: number,
  ) {
    super(message);
    this.name = "MilkError";
  }
}

export const isWritable = (node: Node): boolean =>
  node.k === "var" || node.k === "mem" || node.k === "set" || (node.k === "if" && isWritable(node.yes) && isWritable(node.no)) || (node.k === "seq" && node.list.length > 0 && isWritable(node.list[node.list.length - 1]));

export const seq = (list: Node[]): Node => (list.length === 1 ? list[0] : { k: "seq", list });

/** What a node is made of. */
export const children = (node: Node): Node[] => {
  switch (node.k) {
    case "num":
    case "var":
      return [];
    case "mem":
      return [node.at];
    case "neg":
    case "not":
      return [node.a];
    case "bin":
      return [node.a, node.b];
    case "set":
      return [node.to, node.b];
    case "if":
      return [node.test, node.yes, node.no];
    case "seq":
      return node.list;
    case "loop":
      return [node.count, node.body];
    case "while":
      return [node.test, node.body, node.after].filter((n) => n !== null);
    case "call":
      return node.args;
  }
};

/** Calls `visit` for a node and everything in it. */
export function walk(node: Node, visit: (node: Node) => void): void {
  visit(node);
  for (const n of children(node)) walk(n, visit);
}

/** Higher trees than this would exhaust the stack: a sum of a thousand parts is one, too. */
const HIGHEST = 1500;

/** The tree itself if everything after this can work through it; throws otherwise. */
export function checked(tree: Node): Node {
  let level = [tree];
  for (let height = 0; level.length; height += 1) {
    if (height > HIGHEST) throw new MilkError("The equations are nested too deeply", 0);
    level = level.flatMap(children);
  }
  return tree;
}

/**
 * Whether one run can read what the last one left: a variable read before it's written, a buffer, chance. If not, runs
 * with the same input give the same result. `given`: what is set anew before every run.
 */
export function carries(tree: Node, given: readonly string[]): boolean {
  const written = new Set<string>();
  let found = false;
  walk(tree, (n) => {
    if (n.k === "set" && n.to.k === "var") written.add(n.to.name);
    // Everything out of the ordinary counts as yes.
    if (n.k === "mem" || n.k === "while" || (n.k === "set" && n.to.k !== "var") || (n.k === "var" && n.name.startsWith("reg"))) found = true;
    if (n.k === "call" && (n.f === "rand" || n.f === "random" || n.f === "memcpy" || n.f === "memset")) found = true;
  });
  const visit = (n: Node, sure: Set<string>): void => {
    if (n.k === "var") {
      if (written.has(n.name) && !sure.has(n.name)) found = true;
    } else if (n.k === "set") {
      if (n.op) visit(n.to, sure);
      visit(n.b, sure);
      if (n.to.k === "var") sure.add(n.to.name);
    } else if (n.k === "if") {
      visit(n.test, sure);
      const yes = new Set(sure);
      const no = new Set(sure);
      visit(n.yes, yes);
      visit(n.no, no);
      for (const name of yes) if (no.has(name)) sure.add(name);
    } else if (n.k === "loop") {
      visit(n.count, sure);
      visit(n.body, new Set(sure));
    } else if (n.k === "bin") {
      visit(n.a, sure);
      visit(n.b, n.op === "&&" || n.op === "||" ? new Set(sure) : sure);
    } else if (n.k === "neg" || n.k === "not") visit(n.a, sure);
    else if (n.k === "seq") for (const s of n.list) visit(s, sure);
    else if (n.k === "call") for (const a of n.args) visit(a, sure);
  };
  if (!found) visit(tree, new Set(given));
  return found;
}
