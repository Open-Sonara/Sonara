/**
 * Condition trees (contract §5): nested all/any/not groups of comparisons. The builder edits them through these pure
 * helpers, addressing a node by its path of child indexes from the root group (a `not` has one child, index 0).
 */
import type { FlowCatalog, FlowCatalogField, FlowComparison, FlowCondition, FlowOperator, FlowValueType } from "../types";

export type ConditionPath = number[];
export type GroupMode = "all" | "any";

export const EXPR_PREFIX = "expr:";

export const OPERATOR_LABELS: Record<FlowOperator, string> = {
  eq: "is",
  ne: "is not",
  contains: "contains",
  not_contains: "doesn’t contain",
  starts_with: "starts with",
  ends_with: "ends with",
  gt: "is more than",
  lt: "is less than",
  gte: "is at least",
  lte: "is at most",
  between: "is between",
  exists: "exists",
  not_exists: "doesn’t exist",
  empty: "is empty",
  not_empty: "isn’t empty",
  matches: "matches the pattern",
  in_last: "is within the last",
  not_in_last: "isn’t within the last",
};

/** Operators for a value type when the catalogue doesn't say (it normally does, per field and per type). */
const FALLBACK_OPERATORS: Record<FlowValueType, FlowOperator[]> = {
  text: ["eq", "ne", "contains", "not_contains", "starts_with", "ends_with", "matches", "empty", "not_empty", "exists", "not_exists"],
  number: ["eq", "ne", "gt", "lt", "gte", "lte", "between", "exists", "not_exists"],
  bytes: ["gt", "lt", "gte", "lte", "between"],
  duration: ["eq", "gt", "lt", "gte", "lte", "between"],
  boolean: ["eq", "ne"],
  date: ["gt", "lt", "between", "in_last", "not_in_last", "exists", "not_exists"],
  list: ["contains", "not_contains", "empty", "not_empty"],
  enum: ["eq", "ne"],
  object: ["exists", "not_exists", "empty", "not_empty"],
};

/** Every operator, offered for free `expr:` comparisons. */
export const ALL_OPERATORS = Object.keys(OPERATOR_LABELS) as FlowOperator[];

const NO_VALUE: ReadonlySet<FlowOperator> = new Set(["exists", "not_exists", "empty", "not_empty"]);

export function opNeedsValue(op: FlowOperator): boolean {
  return !NO_VALUE.has(op);
}

export function isComparison(c: FlowCondition): c is FlowComparison {
  return typeof (c as FlowComparison).field === "string";
}

export function isNot(c: FlowCondition): c is { not: FlowCondition } {
  return Boolean(c) && typeof c === "object" && "not" in c;
}

export function groupMode(c: FlowCondition): GroupMode | null {
  if ("all" in c && Array.isArray(c.all)) return "all";
  if ("any" in c && Array.isArray(c.any)) return "any";
  return null;
}

export function groupChildren(c: FlowCondition): FlowCondition[] {
  if ("all" in c && Array.isArray(c.all)) return c.all;
  if ("any" in c && Array.isArray(c.any)) return c.any;
  return [];
}

function makeGroup(mode: GroupMode, children: FlowCondition[]): FlowCondition {
  return mode === "all" ? { all: children } : { any: children };
}

/** Reads an untrusted config value as a tree whose root is a group (`{all: []}` when empty or invalid). */
export function normalizeCondition(value: unknown): FlowCondition {
  const clean = (v: unknown): FlowCondition | null => {
    if (!v || typeof v !== "object" || Array.isArray(v)) return null;
    const o = v as Record<string, unknown>;
    if (Array.isArray(o.all)) return { all: o.all.map(clean).filter((x): x is FlowCondition => x !== null) };
    if (Array.isArray(o.any)) return { any: o.any.map(clean).filter((x): x is FlowCondition => x !== null) };
    if ("not" in o) {
      const inner = clean(o.not);
      return inner ? { not: inner } : null;
    }
    if (typeof o.field === "string" && typeof o.op === "string") {
      const cmp: FlowComparison = { field: o.field, op: o.op as FlowOperator };
      if ("value" in o) cmp.value = o.value;
      return cmp;
    }
    return null;
  };
  const tree = clean(value);
  if (!tree) return { all: [] };
  return groupMode(tree) ? tree : { all: [tree] };
}

export function getAt(tree: FlowCondition, path: ConditionPath): FlowCondition | null {
  let node: FlowCondition | null = tree;
  for (const i of path) {
    if (!node) return null;
    if (isNot(node)) node = i === 0 ? node.not : null;
    else node = groupChildren(node)[i] ?? null;
  }
  return node;
}

/** Replaces the node at `path` with `fn(node)`; `fn` returning null removes it. */
export function updateAt(tree: FlowCondition, path: ConditionPath, fn: (node: FlowCondition) => FlowCondition | null): FlowCondition {
  const go = (node: FlowCondition, depth: number): FlowCondition | null => {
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

export function removeAt(tree: FlowCondition, path: ConditionPath): FlowCondition {
  if (path.length === 0) return { all: [] };
  return updateAt(tree, path, () => null);
}

/** Appends a child to the group at `path`. */
export function addChild(tree: FlowCondition, path: ConditionPath, child: FlowCondition): FlowCondition {
  return updateAt(tree, path, (node) => {
    const mode = groupMode(node);
    return mode ? makeGroup(mode, [...groupChildren(node), child]) : node;
  });
}

export function setGroupMode(tree: FlowCondition, path: ConditionPath, mode: GroupMode): FlowCondition {
  return updateAt(tree, path, (node) => (groupMode(node) ? makeGroup(mode, groupChildren(node)) : node));
}

/** Wraps the node in `not`, or unwraps it when it already is one. */
export function toggleNot(tree: FlowCondition, path: ConditionPath): FlowCondition {
  return updateAt(tree, path, (node) => (isNot(node) ? node.not : { not: node }));
}

/** Moves a child within its group by `delta` places. */
export function moveChild(tree: FlowCondition, path: ConditionPath, delta: number): FlowCondition {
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

export function countComparisons(tree: FlowCondition | null | undefined): number {
  if (!tree) return 0;
  if (isComparison(tree)) return 1;
  if (isNot(tree)) return countComparisons(tree.not);
  return groupChildren(tree).reduce((sum, c) => sum + countComparisons(c), 0);
}

// --- fields and operators ----------------------------------------------------------------------------------------

export function isExpressionField(field: string): boolean {
  return field.startsWith(EXPR_PREFIX);
}

export function operatorsFor(field: FlowCatalogField | undefined, catalog: Pick<FlowCatalog, "operators"> | null, fieldId?: string): FlowOperator[] {
  if (fieldId && isExpressionField(fieldId)) return ALL_OPERATORS;
  if (!field) return ALL_OPERATORS;
  if (field.operators.length > 0) return field.operators;
  return catalog?.operators[field.type] ?? FALLBACK_OPERATORS[field.type] ?? ALL_OPERATORS;
}

function emptyValueFor(type: FlowValueType | undefined, op: FlowOperator): unknown {
  if (!opNeedsValue(op)) return undefined;
  if (op === "between") return type === "date" ? ["", ""] : [null, null];
  if (op === "in_last" || op === "not_in_last") return 86_400;
  if (type === "boolean") return true;
  if (type === "number" || type === "bytes" || type === "duration") return null;
  return "";
}

function withValue(field: string, op: FlowOperator, value: unknown): FlowComparison {
  return value === undefined ? { field, op } : { field, op, value };
}

export function newComparison(field: FlowCatalogField | undefined, catalog: Pick<FlowCatalog, "operators"> | null): FlowComparison {
  if (!field) return { field: `${EXPR_PREFIX}`, op: "eq", value: "" };
  const op = operatorsFor(field, catalog)[0] ?? "eq";
  return withValue(field.id, op, field.type === "enum" ? (field.options?.[0]?.value ?? "") : emptyValueFor(field.type, op));
}

/** Changes the field, keeping the operator when the new field allows it and resetting the value to fit. */
export function changeField(cmp: FlowComparison, fieldId: string, field: FlowCatalogField | undefined, catalog: Pick<FlowCatalog, "operators"> | null): FlowComparison {
  const ops = operatorsFor(field, catalog, fieldId);
  const op = ops.includes(cmp.op) ? cmp.op : (ops[0] ?? "eq");
  const value = field?.type === "enum" && opNeedsValue(op) && op !== "between" ? (field.options?.[0]?.value ?? "") : emptyValueFor(field?.type ?? "text", op);
  return withValue(fieldId, op, value);
}

/** Changes the operator, reshaping the value (two values for `between`, a duration for `in_last`, none for `exists`). */
export function changeOperator(cmp: FlowComparison, op: FlowOperator, type: FlowValueType | undefined): FlowComparison {
  if (!opNeedsValue(op)) return { field: cmp.field, op };
  const wasRange = cmp.op === "between";
  const wasPeriod = cmp.op === "in_last" || cmp.op === "not_in_last";
  const isRange = op === "between";
  const isPeriod = op === "in_last" || op === "not_in_last";
  if (wasRange === isRange && wasPeriod === isPeriod && opNeedsValue(cmp.op)) return withValue(cmp.field, op, cmp.value);
  if (isRange && !wasPeriod && opNeedsValue(cmp.op) && cmp.value !== undefined && !Array.isArray(cmp.value)) {
    return { field: cmp.field, op, value: [cmp.value, type === "date" ? "" : null] };
  }
  return withValue(cmp.field, op, emptyValueFor(type, op));
}

export function fieldsByGroup(fields: FlowCatalogField[]): { group: string; fields: FlowCatalogField[] }[] {
  const groups = new Map<string, FlowCatalogField[]>();
  for (const f of fields) {
    const list = groups.get(f.group);
    if (list) list.push(f);
    else groups.set(f.group, [f]);
  }
  return [...groups].map(([group, list]) => ({ group, fields: list }));
}

/** One comparison in words, for node summaries ("Genre contains Rock"). */
export function describeComparison(cmp: FlowComparison, fields: FlowCatalogField[]): string {
  const field = fields.find((f) => f.id === cmp.field);
  const name = isExpressionField(cmp.field) ? cmp.field.slice(EXPR_PREFIX.length).trim() || "expression" : (field?.label ?? cmp.field);
  const op = OPERATOR_LABELS[cmp.op] ?? cmp.op;
  if (!opNeedsValue(cmp.op)) return `${name} ${op}`;
  const show = (v: unknown): string => {
    if (v === null || v === undefined || v === "") return "…";
    if (field?.type === "enum") return field.options?.find((o) => o.value === v)?.label ?? String(v);
    if (typeof v === "boolean") return v ? "yes" : "no";
    return String(v);
  };
  if (cmp.op === "between" && Array.isArray(cmp.value)) return `${name} ${op} ${show(cmp.value[0])} and ${show(cmp.value[1])}`;
  if ((cmp.op === "in_last" || cmp.op === "not_in_last") && typeof cmp.value === "number") return `${name} ${op} ${formatSeconds(cmp.value)}`;
  return `${name} ${op} ${show(cmp.value)}`;
}

export function describeCondition(tree: FlowCondition | null | undefined, fields: FlowCatalogField[]): string {
  if (!tree) return "No conditions";
  const count = countComparisons(tree);
  if (count === 0) return "No conditions";
  const find = (c: FlowCondition): FlowComparison | null => {
    if (isComparison(c)) return c;
    if (isNot(c)) return find(c.not);
    for (const child of groupChildren(c)) {
      const hit = find(child);
      if (hit) return hit;
    }
    return null;
  };
  const first = find(tree);
  const text = first ? describeComparison(first, fields) : "";
  return count > 1 ? `${text} (+${count - 1} more)` : text;
}

/** 90 → "1 min 30 s", 86400 → "1 day". */
export function formatSeconds(total: number): string {
  if (!Number.isFinite(total)) return "";
  const units: [number, string, string][] = [
    [604_800, "week", "weeks"],
    [86_400, "day", "days"],
    [3_600, "hour", "hours"],
    [60, "min", "min"],
    [1, "s", "s"],
  ];
  let rest = Math.max(0, Math.round(total));
  if (rest === 0) return "0 s";
  const parts: string[] = [];
  for (const [size, one, many] of units) {
    if (rest >= size) {
      const n = Math.floor(rest / size);
      rest -= n * size;
      parts.push(`${n} ${n === 1 ? one : many}`);
    }
    if (parts.length === 2) break;
  }
  return parts.join(" ");
}
