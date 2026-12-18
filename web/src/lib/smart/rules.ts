import type { RuleCondition, RuleGroup, RuleMatch, RulePeriod, SmartField } from "@/lib/api/types";

/** Editor model: the API rule tree plus stable ids for React keys and error mapping. */
export interface EditorCondition {
  type: "condition";
  id: string;
  field: string;
  op: string;
  value: unknown;
  value2: unknown;
  /** Null: none is needed, or all time. */
  period: RulePeriod | null;
}

export interface EditorGroup {
  type: "group";
  id: string;
  match: RuleMatch;
  rules: EditorNode[];
}

export type EditorNode = EditorCondition | EditorGroup;

export interface RuleLimits {
  maxDepth: number;
  maxConditions: number;
}

export const DEFAULT_LIMITS: RuleLimits = { maxDepth: 4, maxConditions: 50 };

let counter = 0;
const nextId = () => `n${++counter}`;

/** Ops that take no value. */
export const VALUELESS_OPS = new Set(["empty", "not_empty"]);

export function opNeedsValue(op: string): boolean {
  return !VALUELESS_OPS.has(op);
}

export function isGroup(node: RuleCondition | RuleGroup): node is RuleGroup {
  return Array.isArray((node as RuleGroup).rules);
}

/** A sensible starting value for a field and operator. */
export function defaultValue(field: SmartField | undefined, op: string): unknown {
  if (!field || !opNeedsValue(op)) return null;
  if (field.kind === "bool") return true;
  if (field.kind === "date") return op === "in_last" || op === "not_in_last" ? 30 : "";
  return null;
}

/** The period a condition starts with: one is only asked for where the field can't do without. */
export function defaultPeriod(field: SmartField | undefined): RulePeriod | null {
  return field?.period === "needed" ? { preset: "year" } : null;
}

export function newCondition(field?: SmartField): EditorCondition {
  const op = field?.ops[0] ?? "eq";
  return { type: "condition", id: nextId(), field: field?.name ?? "", op, value: defaultValue(field, op), value2: null, period: defaultPeriod(field) };
}

export function newGroup(match: RuleMatch = "all", rules: EditorNode[] = []): EditorGroup {
  return { type: "group", id: nextId(), match, rules };
}

export function fromApi(tree: RuleGroup | null | undefined): EditorGroup {
  const convert = (group: RuleGroup): EditorGroup => ({
    type: "group",
    id: nextId(),
    match: group.match === "any" ? "any" : "all",
    rules: (group.rules ?? []).map((node) =>
      isGroup(node)
        ? convert(node)
        : { type: "condition" as const, id: nextId(), field: node.field, op: node.op, value: node.value ?? null, value2: node.value2 ?? null, period: node.period ?? null },
    ),
  });
  return convert(tree ?? { match: "all", rules: [] });
}

/** The request tree: no ids, no value for valueless ops, value2 only for "between". */
export function toApi(group: EditorGroup): RuleGroup {
  return {
    match: group.match,
    rules: group.rules.map((node) => {
      if (node.type === "group") return toApi(node);
      const out: RuleCondition = { field: node.field, op: node.op };
      if (opNeedsValue(node.op)) out.value = node.value;
      if (node.op === "between") out.value2 = node.value2;
      if (node.period) out.period = node.period;
      return out;
    }),
  };
}

export function countConditions(group: EditorGroup): number {
  return group.rules.reduce((n, node) => n + (node.type === "group" ? countConditions(node) : 1), 0);
}

/** Depth of a group within the tree (the root is 1), or 0 when not found. */
export function depthOf(root: EditorGroup, id: string, depth = 1): number {
  if (root.id === id) return depth;
  for (const node of root.rules) {
    if (node.type === "group") {
      const d = depthOf(node, id, depth + 1);
      if (d) return d;
    }
  }
  return 0;
}

export function canAddCondition(root: EditorGroup, limits: RuleLimits = DEFAULT_LIMITS): boolean {
  return countConditions(root) < limits.maxConditions;
}

/** A new group (with its first condition) fits under `groupId`. */
export function canAddGroup(root: EditorGroup, groupId: string, limits: RuleLimits = DEFAULT_LIMITS): boolean {
  const depth = depthOf(root, groupId);
  return depth > 0 && depth < limits.maxDepth && canAddCondition(root, limits);
}

function mapGroups(group: EditorGroup, fn: (g: EditorGroup) => EditorGroup): EditorGroup {
  const rules = group.rules.map((node) => (node.type === "group" ? mapGroups(node, fn) : node));
  return fn(rules.every((r, i) => r === group.rules[i]) ? group : { ...group, rules });
}

export type RuleAction =
  | { type: "reset"; root: EditorGroup }
  | { type: "add_condition"; groupId: string; field?: SmartField }
  | { type: "add_group"; groupId: string; field?: SmartField }
  | { type: "remove"; id: string }
  | { type: "set_match"; groupId: string; match: RuleMatch }
  | { type: "update"; id: string; patch: Partial<Omit<EditorCondition, "type" | "id">> }
  | { type: "move"; id: string; delta: number };

/**
 * The builder's reducer. Limits (depth, condition count) are enforced here
 * so the UI can't create a tree the API will reject.
 */
export function rulesReducer(limits: RuleLimits = DEFAULT_LIMITS) {
  return (state: EditorGroup, action: RuleAction): EditorGroup => {
    switch (action.type) {
      case "reset":
        return action.root;
      case "add_condition":
        if (!canAddCondition(state, limits)) return state;
        return mapGroups(state, (g) => (g.id === action.groupId ? { ...g, rules: [...g.rules, newCondition(action.field)] } : g));
      case "add_group":
        if (!canAddGroup(state, action.groupId, limits)) return state;
        return mapGroups(state, (g) =>
          g.id === action.groupId ? { ...g, rules: [...g.rules, newGroup(g.match === "all" ? "any" : "all", [newCondition(action.field)])] } : g,
        );
      case "remove":
        if (action.id === state.id) return state;
        return mapGroups(state, (g) => (g.rules.some((r) => r.id === action.id) ? { ...g, rules: g.rules.filter((r) => r.id !== action.id) } : g));
      case "set_match":
        return mapGroups(state, (g) => (g.id === action.groupId ? { ...g, match: action.match } : g));
      case "update":
        return mapGroups(state, (g) =>
          g.rules.some((r) => r.id === action.id)
            ? { ...g, rules: g.rules.map((r) => (r.id === action.id && r.type === "condition" ? { ...r, ...action.patch } : r)) }
            : g,
        );
      case "move":
        return mapGroups(state, (g) => {
          const index = g.rules.findIndex((r) => r.id === action.id);
          const target = index + action.delta;
          if (index === -1 || target < 0 || target >= g.rules.length) return g;
          const rules = [...g.rules];
          const [node] = rules.splice(index, 1);
          rules.splice(target, 0, node);
          return { ...g, rules };
        });
      default:
        return state;
    }
  };
}

/** Changing a condition's field keeps the operator when the new field supports it, otherwise picks its first. */
export function changeField(condition: EditorCondition, field: SmartField): Partial<EditorCondition> {
  const op = field.ops.includes(condition.op) ? condition.op : field.ops[0];
  const period = field.period && condition.period ? condition.period : defaultPeriod(field);
  return { field: field.name, op, value: defaultValue(field, op), value2: null, period };
}

export function changeOp(condition: EditorCondition, field: SmartField | undefined, op: string): Partial<EditorCondition> {
  const wasDays = condition.op === "in_last" || condition.op === "not_in_last";
  const isDays = op === "in_last" || op === "not_in_last";
  const keep = field?.kind !== "date" || wasDays === isDays;
  return { op, value: keep && opNeedsValue(op) ? condition.value : defaultValue(field, op), value2: op === "between" ? condition.value2 : null };
}

/**
 * Maps an API error path ("rules", "rules.rules[2].rules[0]", optionally with
 * a trailing ".value") onto the editor node it refers to.
 */
export function nodeIdForPath(root: EditorGroup, path: string): string | null {
  if (!path.startsWith("rules")) return null;
  let node: EditorNode = root;
  const steps = path.slice("rules".length).match(/\.rules\[(\d+)\]/g) ?? [];
  for (const step of steps) {
    const index = Number(step.match(/\d+/)![0]);
    if (node.type !== "group" || !node.rules[index]) return node.id;
    node = node.rules[index];
  }
  return node.id;
}

/** Field errors keyed by node id, plus anything that isn't about a rule. */
export function mapRuleErrors(root: EditorGroup, fields: Record<string, string>): { byNode: Record<string, string>; other: Record<string, string> } {
  const byNode: Record<string, string> = {};
  const other: Record<string, string> = {};
  for (const [path, message] of Object.entries(fields)) {
    const id = path === "rules" || path.startsWith("rules.") ? nodeIdForPath(root, path) : null;
    if (id) byNode[id] = byNode[id] ? `${byNode[id]} ${message}` : message;
    else other[path] = message;
  }
  return { byNode, other };
}
