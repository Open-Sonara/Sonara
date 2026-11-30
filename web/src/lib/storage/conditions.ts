/**
 * Storage conditions (contract §10): the same tree shape as Flow conditions — `{all: […]}`, `{any: […]}`,
 * `{not: {…}}` and leaves `{field, op, value}` — over the storage field catalogue (GET /storage/rules/fields).
 * The builder addresses a node by its path of child indexes from the root group (a `not` has one child, index 0).
 * Everything here is pure, so the routing rule editor, the migration filters and the tests share it.
 */
import type { ConditionNode, RuleField } from "./types";

export type ConditionPath = number[];
export type GroupMode = "all" | "any";
export interface Leaf {
  field: string;
  op: string;
  value: unknown;
}

/** Groups nest this deep at most (the root is level 1). */
export const MAX_DEPTH = 4;
/** Leaves in one tree at most. */
export const MAX_CONDITIONS = 50;

export const OP_LABELS: Record<string, string> = {
  eq: "is",
  ne: "is not",
  in: "is one of",
  not_in: "is none of",
  contains: "contains",
  not_contains: "doesn’t contain",
  starts_with: "starts with",
  ends_with: "ends with",
  gt: "is more than",
  gte: "is at least",
  lt: "is less than",
  lte: "is at most",
  between: "is between",
  in_last: "is within the last",
  not_in_last: "isn’t within the last",
  before: "is before",
  after: "is after",
  exists: "is set",
  not_exists: "isn’t set",
  empty: "is empty",
  not_empty: "isn’t empty",
  is_true: "is yes",
  is_false: "is no",
};

export function opLabel(op: string): string {
  return OP_LABELS[op] ?? op.replace(/_/g, " ");
}

const VALUELESS = new Set(["exists", "not_exists", "empty", "not_empty", "is_true", "is_false"]);
const LIST_OPS = new Set(["in", "not_in"]);
const PERIOD_OPS = new Set(["in_last", "not_in_last"]);

export function opNeedsValue(op: string): boolean {
  return !VALUELESS.has(op);
}

export function isListOp(op: string): boolean {
  return LIST_OPS.has(op);
}

export function isPeriodOp(op: string): boolean {
  return PERIOD_OPS.has(op);
}

// --- shape --------------------------------------------------------------------------------------------------------

export function isLeaf(node: ConditionNode): node is Leaf {
  return Boolean(node) && typeof (node as Leaf).field === "string";
}

export function isNot(node: ConditionNode): node is { not: ConditionNode } {
  return Boolean(node) && typeof node === "object" && "not" in node;
}

export function groupMode(node: ConditionNode): GroupMode | null {
  if ("all" in node && Array.isArray(node.all)) return "all";
  if ("any" in node && Array.isArray(node.any)) return "any";
  return null;
}

export function groupChildren(node: ConditionNode): ConditionNode[] {
  if ("all" in node && Array.isArray(node.all)) return node.all;
  if ("any" in node && Array.isArray(node.any)) return node.any;
  return [];
}

function makeGroup(mode: GroupMode, children: ConditionNode[]): ConditionNode {
  return mode === "all" ? { all: children } : { any: children };
}

export const EMPTY_TREE: ConditionNode = { all: [] };

/** Reads a stored or untrusted tree; the result's root is always a group (`{all: []}` when empty or invalid). */
export function normalizeConditions(value: unknown): ConditionNode {
  const clean = (v: unknown): ConditionNode | null => {
    if (!v || typeof v !== "object" || Array.isArray(v)) return null;
    const o = v as Record<string, unknown>;
    if (Array.isArray(o.all)) return { all: o.all.map(clean).filter((x): x is ConditionNode => x !== null) };
    if (Array.isArray(o.any)) return { any: o.any.map(clean).filter((x): x is ConditionNode => x !== null) };
    if ("not" in o) {
      const inner = clean(o.not);
      return inner ? { not: inner } : null;
    }
    if (typeof o.field === "string" && typeof o.op === "string") return { field: o.field, op: o.op, value: o.value ?? null };
    return null;
  };
  const tree = clean(value);
  if (!tree) return { all: [] };
  return groupMode(tree) ? tree : { all: [tree] };
}

// --- editing ------------------------------------------------------------------------------------------------------

export function getAt(tree: ConditionNode, path: ConditionPath): ConditionNode | null {
  let node: ConditionNode | null = tree;
  for (const i of path) {
    if (!node) return null;
    if (isNot(node)) node = i === 0 ? node.not : null;
    else node = groupChildren(node)[i] ?? null;
  }
  return node;
}

/** Replaces the node at `path` with `fn(node)`; `fn` returning null removes it. */
export function updateAt(tree: ConditionNode, path: ConditionPath, fn: (node: ConditionNode) => ConditionNode | null): ConditionNode {
  const go = (node: ConditionNode, depth: number): ConditionNode | null => {
    if (depth === path.length) return fn(node);
    const i = path[depth];
    if (isNot(node)) {
      if (i !== 0) return node;
      const inner = go(node.not, depth + 1);
      return inner ? { not: inner } : null;
    }
    const mode = groupMode(node);
    if (!mode) return node;
    const children = groupChildren(node);
    if (i < 0 || i >= children.length) return node;
    const next = go(children[i], depth + 1);
    const copy = [...children];
    if (next === null) copy.splice(i, 1);
    else copy[i] = next;
    return makeGroup(mode, copy);
  };
  return go(tree, 0) ?? { all: [] };
}

export function removeAt(tree: ConditionNode, path: ConditionPath): ConditionNode {
  if (path.length === 0) return { all: [] };
  return updateAt(tree, path, () => null);
}

/** Appends a child to the group at `path`. */
export function addChild(tree: ConditionNode, path: ConditionPath, child: ConditionNode): ConditionNode {
  return updateAt(tree, path, (node) => {
    const mode = groupMode(node);
    return mode ? makeGroup(mode, [...groupChildren(node), child]) : node;
  });
}

export function setGroupMode(tree: ConditionNode, path: ConditionPath, mode: GroupMode): ConditionNode {
  return updateAt(tree, path, (node) => (groupMode(node) ? makeGroup(mode, groupChildren(node)) : node));
}

/** Wraps the node in `not`, or unwraps it when it already is one. */
export function toggleNot(tree: ConditionNode, path: ConditionPath): ConditionNode {
  if (path.length === 0) return tree;
  return updateAt(tree, path, (node) => (isNot(node) ? node.not : { not: node }));
}

/** Moves a child within its group by `delta` places. */
export function moveChild(tree: ConditionNode, path: ConditionPath, delta: number): ConditionNode {
  if (path.length === 0) return tree;
  const parentPath = path.slice(0, -1);
  const i = path[path.length - 1];
  return updateAt(tree, parentPath, (node) => {
    const mode = groupMode(node);
    if (!mode) return node;
    const children = [...groupChildren(node)];
    const j = i + delta;
    if (j < 0 || j >= children.length) return node;
    [children[i], children[j]] = [children[j], children[i]];
    return makeGroup(mode, children);
  });
}

export function countLeaves(tree: ConditionNode | null | undefined): number {
  if (!tree) return 0;
  if (isLeaf(tree)) return 1;
  if (isNot(tree)) return countLeaves(tree.not);
  return groupChildren(tree).reduce((sum, c) => sum + countLeaves(c), 0);
}

/** How many group levels the node at `path` sits in (the root group is 1); a `not` doesn't add a level. */
export function groupDepth(tree: ConditionNode, path: ConditionPath): number {
  let depth = groupMode(tree) ? 1 : 0;
  let node: ConditionNode | null = tree;
  for (const i of path) {
    if (!node) break;
    node = isNot(node) ? node.not : (groupChildren(node)[i] ?? null);
    if (node && groupMode(node)) depth += 1;
  }
  return depth;
}

export function canAddLeaf(tree: ConditionNode): boolean {
  return countLeaves(tree) < MAX_CONDITIONS;
}

/** A new group (with its first leaf) fits inside the group at `path`. */
export function canAddGroup(tree: ConditionNode, path: ConditionPath): boolean {
  return canAddLeaf(tree) && groupDepth(tree, path) < MAX_DEPTH;
}

// --- leaves and values --------------------------------------------------------------------------------------------

/** A starting value that fits the field and operator. Durations (`in_last`) are seconds; bytes are bytes. */
export function defaultValue(field: RuleField | undefined, op: string): unknown {
  if (!opNeedsValue(op)) return null;
  if (isPeriodOp(op)) return 30 * 86_400;
  if (op === "between") return [null, null];
  if (isListOp(op)) return [];
  switch (field?.type) {
    case "boolean":
      return true;
    case "enum":
      return field.options?.[0]?.value ?? "";
    case "number":
    case "bytes":
      return null;
    default:
      return "";
  }
}

export function newLeaf(field: RuleField | undefined): Leaf {
  const op = field?.ops[0] ?? "eq";
  return { field: field?.id ?? "", op, value: defaultValue(field, op) };
}

/** Changes the field, keeping the operator when the new field has it and resetting the value to fit. */
export function changeLeafField(leaf: Leaf, field: RuleField): Leaf {
  const op = field.ops.includes(leaf.op) ? leaf.op : (field.ops[0] ?? "eq");
  return { field: field.id, op, value: defaultValue(field, op) };
}

/** Changes the operator, keeping the value when its shape still fits (one value, two, a list or a period). */
export function changeLeafOp(leaf: Leaf, op: string, field: RuleField | undefined): Leaf {
  const shape = (o: string) => (!opNeedsValue(o) ? "none" : o === "between" ? "pair" : isListOp(o) ? "list" : isPeriodOp(o) ? "period" : "one");
  if (shape(op) === shape(leaf.op) && opNeedsValue(op)) return { field: leaf.field, op, value: leaf.value };
  return { field: leaf.field, op, value: defaultValue(field, op) };
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function isNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** What's wrong with one leaf, or null when it's complete. */
export function leafProblem(leaf: Leaf, field: RuleField | undefined): string | null {
  if (!leaf.field) return "Choose a field.";
  if (!field) return "This field isn’t offered any more. Choose another.";
  if (!field.ops.includes(leaf.op)) return "Choose a comparison.";
  if (!opNeedsValue(leaf.op)) return null;
  const v = leaf.value;
  if (isPeriodOp(leaf.op)) return isNumber(v) && v > 0 ? null : "Enter a period longer than zero.";
  if (leaf.op === "between") {
    if (!Array.isArray(v) || v.length !== 2) return "Enter both ends of the range.";
    const [a, b] = v as unknown[];
    if (field.type === "date") {
      if (typeof a !== "string" || typeof b !== "string" || !DATE_RE.test(a) || !DATE_RE.test(b)) return "Enter both dates.";
      return a <= b ? null : "The first date must come before the second.";
    }
    if (!isNumber(a) || !isNumber(b)) return "Enter both ends of the range.";
    return a <= b ? null : "The first number must be the smaller one.";
  }
  if (isListOp(leaf.op)) return Array.isArray(v) && v.length > 0 ? null : "Choose at least one value.";
  switch (field.type) {
    case "number":
    case "bytes":
      if (!isNumber(v)) return "Enter a number.";
      return v < 0 ? "Enter zero or more." : null;
    case "boolean":
      return typeof v === "boolean" ? null : "Choose yes or no.";
    case "enum":
      return typeof v === "string" && (field.options ?? []).some((o) => o.value === v) ? null : "Choose a value.";
    case "date":
      return typeof v === "string" && DATE_RE.test(v) ? null : "Enter a date.";
    default:
      return typeof v === "string" && v.trim() ? null : "Enter a value.";
  }
}

/** Problems by node path (`"0.1"`; the root is `""`). Empty when every leaf is complete. */
export function validateConditions(tree: ConditionNode, fields: RuleField[]): Record<string, string> {
  const byId = new Map(fields.map((f) => [f.id, f]));
  const problems: Record<string, string> = {};
  const walk = (node: ConditionNode, path: ConditionPath) => {
    if (isLeaf(node)) {
      const problem = leafProblem(node, byId.get(node.field));
      if (problem) problems[path.join(".")] = problem;
    } else if (isNot(node)) walk(node.not, [...path, 0]);
    else groupChildren(node).forEach((child, i) => walk(child, [...path, i]));
  };
  walk(tree, []);
  if (countLeaves(tree) > MAX_CONDITIONS) problems[""] = `Use ${MAX_CONDITIONS} conditions or fewer.`;
  return problems;
}

/**
 * The tree as the API takes it: empty groups (and `not`s around nothing) dropped, a group of one kept as is, text
 * trimmed, no value for operators that take none, and null when nothing is left (everything matches).
 */
export function serializeConditions(tree: ConditionNode | null | undefined): ConditionNode | null {
  const clean = (node: ConditionNode): ConditionNode | null => {
    if (isLeaf(node)) {
      if (!opNeedsValue(node.op)) return { field: node.field, op: node.op, value: null };
      const value = typeof node.value === "string" ? node.value.trim() : node.value;
      return { field: node.field, op: node.op, value };
    }
    if (isNot(node)) {
      const inner = clean(node.not);
      return inner ? { not: inner } : null;
    }
    const mode = groupMode(node);
    if (!mode) return null;
    const children = groupChildren(node).map(clean).filter((c): c is ConditionNode => c !== null);
    return children.length ? makeGroup(mode, children) : null;
  };
  if (!tree) return null;
  return clean(tree);
}

// --- words --------------------------------------------------------------------------------------------------------

const BYTE_STEPS: [number, string][] = [
  [1024 ** 4, "TB"],
  [1024 ** 3, "GB"],
  [1024 ** 2, "MB"],
  [1024, "KB"],
];

/** 1073741824 → "1 GB" (binary multiples, as sizes are shown everywhere else). */
export function bytesWords(bytes: number): string {
  for (const [size, unit] of BYTE_STEPS) {
    if (bytes >= size) {
      const n = bytes / size;
      return `${Number.isInteger(n) ? n : n.toFixed(1)} ${unit}`;
    }
  }
  return `${bytes} B`;
}

/** 2592000 → "30 days", 86400 → "1 day", 3600 → "1 hour". */
export function periodWords(seconds: number): string {
  const units: [number, string, string][] = [
    [604_800, "week", "weeks"],
    [86_400, "day", "days"],
    [3_600, "hour", "hours"],
    [60, "minute", "minutes"],
  ];
  for (const [size, one, many] of units) {
    if (seconds >= size && seconds % size === 0) {
      const n = seconds / size;
      return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
    }
  }
  return `${seconds.toLocaleString("en-US")} seconds`;
}

function valueWords(v: unknown, field: RuleField | undefined): string {
  if (v === null || v === undefined || v === "") return "…";
  if (Array.isArray(v)) return v.map((x) => valueWords(x, field)).join(", ") || "…";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (field?.type === "enum") return field.options?.find((o) => o.value === v)?.label ?? String(v);
  if (field?.type === "bytes" && typeof v === "number") return bytesWords(v);
  if (typeof v === "number") return v.toLocaleString("en-US");
  return String(v);
}

/** One leaf in words: "Size is more than 100 MB", "Last played isn’t within the last 1 year". */
export function describeLeaf(leaf: Leaf, fields: RuleField[]): string {
  const field = fields.find((f) => f.id === leaf.field);
  const name = field?.label ?? leaf.field;
  const op = opLabel(leaf.op);
  if (!opNeedsValue(leaf.op)) return `${name} ${op}`;
  if (isPeriodOp(leaf.op) && typeof leaf.value === "number") return `${name} ${op} ${periodWords(leaf.value)}`;
  if (leaf.op === "between" && Array.isArray(leaf.value)) return `${name} ${op} ${valueWords(leaf.value[0], field)} and ${valueWords(leaf.value[1], field)}`;
  return `${name} ${op} ${valueWords(leaf.value, field)}`;
}

/** A short summary of a tree: its first leaf, plus how many more there are. */
export function describeConditions(tree: ConditionNode | null | undefined, fields: RuleField[]): string {
  const count = countLeaves(tree);
  if (!tree || count === 0) return "Everything of this type";
  const find = (n: ConditionNode, negated: boolean): { leaf: Leaf; negated: boolean } | null => {
    if (isLeaf(n)) return { leaf: n, negated };
    if (isNot(n)) return find(n.not, !negated);
    for (const c of groupChildren(n)) {
      const hit = find(c, negated);
      if (hit) return hit;
    }
    return null;
  };
  const first = find(tree, false);
  const text = first ? `${first.negated ? "Not: " : ""}${describeLeaf(first.leaf, fields)}` : "";
  return count > 1 ? `${text} (and ${count - 1} more)` : text;
}
