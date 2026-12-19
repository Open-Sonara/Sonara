/**
 * Sonara Insights (Phase 43): a filter while somebody edits it. The server's tree (`{"all"}`, `{"any"}`, `{"not"}`, a
 * condition) becomes groups with a match ("all", "any", "none") and conditions with ids, which can be unfinished; and back,
 * with the place of every part in what is sent, so a refusal (`filters.all[1].value`) lands at the condition it's about.
 * Not desktop-synced; no `next/*` imports.
 */
import { isApiError } from "@/lib/api/errors";
import { isCondition, MAX_CONDITIONS, MAX_DEPTH, timeText } from "../filters";
import type { FieldInfo, FilterNode, FilterOp, FilterValue } from "../types";

export const MAX_VALUES = 200;

export type Match = "all" | "any" | "none";

export interface EditCondition {
  type: "condition";
  id: string;
  field: string;
  /** "is" and "is not" are `in` and `not_in` here for fields that take several values, however many are chosen. */
  op: FilterOp;
  /** null: not chosen yet, or not readable. */
  value: FilterValue | null;
}

export interface EditGroup {
  type: "group";
  id: string;
  match: Match;
  parts: EditNode[];
}

export type EditNode = EditCondition | EditGroup;

let made = 0;
const newId = () => `n${(made += 1)}`;

const several = (field: FieldInfo | undefined) => Boolean(field && (field.kind === "choice" || field.kind === "entity") && field.ops.includes("in"));

// --- from the server's tree and back -------------------------------------------------------------------------------------

function conditionOf(node: { field: string; op: FilterOp; value?: FilterValue }, fields: readonly FieldInfo[]): EditCondition {
  const list = several(fields.find((f) => f.key === node.field));
  let { op } = node;
  let value: FilterValue | null = node.value ?? null;
  if (list && (op === "eq" || op === "ne") && value !== null && !Array.isArray(value)) {
    op = op === "eq" ? "in" : "not_in";
    value = [value as string];
  }
  return { type: "condition", id: newId(), field: node.field, op, value };
}

function groupOf(node: FilterNode, fields: readonly FieldInfo[]): EditNode {
  if (isCondition(node)) return conditionOf(node, fields);
  if ("not" in node) {
    const inner = node.not;
    const parts = !isCondition(inner) && "any" in inner ? inner.any : [inner];
    return { type: "group", id: newId(), match: "none", parts: parts.map((p) => groupOf(p, fields)) };
  }
  const match = "all" in node ? "all" : "any";
  return { type: "group", id: newId(), match, parts: ("all" in node ? node.all : node.any).map((p) => groupOf(p, fields)) };
}

/** The tree to edit: always a group, so there is a place to add to. */
export function editTree(filter: FilterNode | null | undefined, fields: readonly FieldInfo[]): EditGroup {
  if (!filter) return { type: "group", id: newId(), match: "all", parts: [] };
  const node = groupOf(filter, fields);
  return node.type === "group" ? node : { type: "group", id: newId(), match: "all", parts: [node] };
}

function conditionNode(c: EditCondition): FilterNode {
  if (c.op === "empty" || c.op === "not_empty") return { field: c.field, op: c.op };
  if ((c.op === "in" || c.op === "not_in") && Array.isArray(c.value) && c.value.length === 1) return { field: c.field, op: c.op === "in" ? "eq" : "ne", value: c.value[0] };
  return { field: c.field, op: c.op, value: c.value as FilterValue };
}

/**
 * What is sent, and where each part is in it ("filters.all[0]" → the condition's id). Empty groups say nothing and are
 * left out; a group of one is opened.
 */
export function sentTree(root: EditGroup, path = "filters"): { filter: FilterNode | null; places: Map<string, string> } {
  const places = new Map<string, string>();
  const hasConditions = (n: EditNode): boolean => n.type === "condition" || n.parts.some(hasConditions);
  const walk = (node: EditNode, at: string): FilterNode => {
    places.set(at, node.id);
    if (node.type === "condition") return conditionNode(node);
    const parts = node.parts.filter(hasConditions);
    if (node.match === "none") {
      if (parts.length === 1) return { not: walk(parts[0], `${at}.not`) };
      places.set(`${at}.not`, node.id);
      return { not: { any: parts.map((p, i) => walk(p, `${at}.not.any[${i}]`)) } };
    }
    if (parts.length === 1) return walk(parts[0], at);
    return node.match === "all" ? { all: parts.map((p, i) => walk(p, `${at}.all[${i}]`)) } : { any: parts.map((p, i) => walk(p, `${at}.any[${i}]`)) };
  };
  if (!hasConditions(root)) return { filter: null, places };
  return { filter: walk(root, path), places };
}

/** How many levels a tree has (a condition is one). */
export function depthOf(node: FilterNode): number {
  if (isCondition(node)) return 1;
  const parts = "not" in node ? [node.not] : "all" in node ? node.all : node.any;
  return 1 + Math.max(...parts.map(depthOf));
}

export function countConditions(node: EditNode): number {
  return node.type === "condition" ? 1 : node.parts.reduce((sum, p) => sum + countConditions(p), 0);
}

// --- changing it -------------------------------------------------------------------------------------------------------------

function change(node: EditGroup, id: string, edit: (parts: EditNode[], index: number) => EditNode[]): EditGroup {
  const index = node.parts.findIndex((p) => p.id === id);
  if (index >= 0) return { ...node, parts: edit(node.parts, index) };
  return { ...node, parts: node.parts.map((p) => (p.type === "group" ? change(p, id, edit) : p)) };
}

export function updateCondition(root: EditGroup, id: string, patch: Partial<Pick<EditCondition, "field" | "op" | "value">>): EditGroup {
  return change(root, id, (parts, index) => parts.map((p, i) => (i === index && p.type === "condition" ? { ...p, ...patch } : p)));
}

export function setMatch(root: EditGroup, id: string, match: Match): EditGroup {
  if (root.id === id) return { ...root, match };
  return change(root, id, (parts, index) => parts.map((p, i) => (i === index && p.type === "group" ? { ...p, match } : p)));
}

export function removePart(root: EditGroup, id: string): EditGroup {
  return change(root, id, (parts, index) => parts.filter((_, i) => i !== index));
}

export function addTo(root: EditGroup, groupId: string, node: EditNode): EditGroup {
  if (root.id === groupId) return { ...root, parts: [...root.parts, node] };
  return { ...root, parts: root.parts.map((p) => (p.type === "group" ? addTo(p, groupId, node) : p)) };
}

/** What a new condition is about until somebody chooses: an artist or the like rather than the day, as the period says that. */
export const firstField = (fields: readonly FieldInfo[]): FieldInfo => fields.find((f) => f.kind === "entity") ?? fields.find((f) => f.kind !== "time") ?? fields[0];

/** A new condition on a field, with nothing chosen yet. */
export function newCondition(field: FieldInfo): EditCondition {
  return { type: "condition", id: newId(), field: field.key, op: firstOp(field), value: field.kind === "bool" ? true : null };
}

export function newGroup(match: Match, parts: EditNode[] = []): EditGroup {
  return { type: "group", id: newId(), match, parts };
}

/** Whether a group may hold another one: groups within groups go as deep as an address holds. */
export function canNest(root: EditGroup, groupId: string): boolean {
  if (countConditions(root) >= MAX_CONDITIONS) return false;
  const cost = (g: EditGroup) => (g.match === "none" ? 2 : 1);
  const levelOf = (g: EditGroup, above: number): number | null => {
    const level = above + cost(g);
    if (g.id === groupId) return level;
    for (const p of g.parts) {
      const found = p.type === "group" ? levelOf(p, level) : null;
      if (found !== null) return found;
    }
    return null;
  };
  // The group in it and the condition in that one.
  return (levelOf(root, 0) ?? MAX_DEPTH) + 2 <= MAX_DEPTH;
}

// --- what a field can be compared with -----------------------------------------------------------------------------------------

const firstOp = (field: FieldInfo): FilterOp => {
  if (several(field)) return "in";
  if (field.kind === "text" && field.ops.includes("contains")) return "contains";
  if (field.kind === "number" && field.ops.includes("gte")) return "gte";
  if (field.kind === "time" && field.ops.includes("gte")) return "gte";
  return field.ops[0] ?? "eq";
};

/** The ways to compare a field, in the order somebody looks for them. One entry for "is", whether one value or several. */
export function opsFor(field: FieldInfo, current?: FilterOp): FilterOp[] {
  const order: FilterOp[] = several(field)
    ? ["in", "not_in", "not_empty", "empty"]
    : field.kind === "text"
      ? ["contains", "not_contains", "eq", "ne", "not_empty", "empty"]
      : field.kind === "time"
        ? ["gte", "gt", "lte", "lt", "between", "eq", "ne"]
        : ["gte", "lte", "gt", "lt", "between", "eq", "ne", "not_empty", "empty"];
  const offered = order.filter((op) => field.ops.includes(op));
  // Came with a link or a saved filter: stays what it is until it's changed.
  return current && !offered.includes(current) ? [current, ...offered] : offered;
}

const wants = (op: FilterOp): "none" | "one" | "two" | "list" => (op === "empty" || op === "not_empty" ? "none" : op === "between" ? "two" : op === "in" || op === "not_in" ? "list" : "one");

/** The value kept when the way to compare changes: what still fits stays. */
export function valueFor(op: FilterOp, before: FilterValue | null): FilterValue | null {
  const want = wants(op);
  if (want === "none") return null;
  if (want === "list") return Array.isArray(before) ? before : before === null || typeof before === "boolean" ? null : [before];
  if (want === "two") return Array.isArray(before) && before.length === 2 ? before : null;
  return Array.isArray(before) ? (before[0] ?? null) : before;
}

// --- what's wrong with it ---------------------------------------------------------------------------------------------------------

/** What is missing or not possible, by condition; what a filter as a whole is too large for sits at the root. */
export function problemsOf(root: EditGroup, fields: readonly FieldInfo[]): Map<string, string> {
  const found = new Map<string, string>();
  const walk = (node: EditNode) => {
    if (node.type === "group") {
      node.parts.forEach(walk);
      return;
    }
    const field = fields.find((f) => f.key === node.field);
    const problem = field ? conditionProblem(node, field) : "This can’t be filtered by here.";
    if (problem) found.set(node.id, problem);
  };
  walk(root);
  if (countConditions(root) > MAX_CONDITIONS) found.set(root.id, `A filter has at most ${MAX_CONDITIONS} conditions.`);
  else if (found.size === 0) {
    const { filter } = sentTree(root);
    if (filter && depthOf(filter) > MAX_DEPTH) found.set(root.id, "These groups are nested too deeply. Take one apart.");
  }
  return found;
}

function conditionProblem(c: EditCondition, field: FieldInfo): string | null {
  if (!field.ops.includes(c.op) && !(several(field) && (c.op === "in" || c.op === "not_in"))) return "Choose how to compare it.";
  const want = wants(c.op);
  if (want === "none") return null;
  const missing = { number: "Enter a number.", text: "Enter some text.", time: field.grain === "day" ? "Choose a day." : "Choose a time.", entity: "Choose at least one.", choice: "Choose at least one.", bool: "Choose yes or no." }[field.kind as string] ?? "Choose a value.";
  if (c.value === null) return want === "two" ? (field.kind === "time" ? "Choose both ends." : "Enter both numbers.") : missing;
  const values = Array.isArray(c.value) ? c.value : [c.value];
  if (values.length === 0) return missing;
  if (want === "list" && values.length > MAX_VALUES) return `At most ${MAX_VALUES} at once.`;
  if (field.kind === "text" && (typeof values[0] !== "string" || !values[0].trim())) return missing;
  if (field.kind === "number") {
    const { minimum: low, maximum: high } = field;
    if (values.some((v) => typeof v !== "number")) return missing;
    // Lengths and sizes are written in other units than they're kept in, so their limits are only "not below zero".
    if (values.some((v) => (low !== null && Number(v) < low) || (high !== null && Number(v) > high))) {
      if (field.unit || low === null || high === null) return low === 0 && high === null ? "It can’t be less than 0." : "That’s outside of what is possible.";
      return `It goes from ${low} to ${high}.`;
    }
  }
  if (want === "two" && values[0] > values[1]) {
    const write = (v: string | number | boolean) => (field.kind === "time" ? timeText(String(v), field.grain) : String(v));
    return field.unit ? "The second value is smaller than the first." : `${write(values[1])} is before ${write(values[0])}. Turn them around.`;
  }
  return null;
}

// --- what the server refused --------------------------------------------------------------------------------------------------------

/**
 * A 422 put at its conditions: `filters.all[1].value: ["Artist needs an id"]`. What is about none of them (or about something
 * else that was sent along) is in `rest`.
 */
export function refusedAt(error: unknown, places: ReadonlyMap<string, string>, path = "filters"): { at: Map<string, string>; rest: string[] } {
  const at = new Map<string, string>();
  const rest: string[] = [];
  const fields = isApiError(error) ? (error.details?.fields as Record<string, string[]> | undefined) : undefined;
  for (const [place, messages] of Object.entries(fields ?? {})) {
    const text = messages.join(" ");
    let where = place;
    let id = places.get(where);
    while (!id && where.startsWith(path) && where.includes(".")) {
      where = where.slice(0, where.lastIndexOf("."));
      id = places.get(where);
    }
    if (id) at.set(id, sentence(text));
    else rest.push(sentence(text));
  }
  return { at, rest };
}

/** The server's messages start with a name and go on in lower case; on a page they're sentences. */
export function sentence(text: string): string {
  const t = text.trim();
  if (!t) return t;
  const capital = t[0].toUpperCase() + t.slice(1);
  return /[.!?…]$/.test(capital) ? capital : `${capital}.`;
}

// --- lengths and sizes as people write them -------------------------------------------------------------------------------------------

/** "4:30", "1:02:03" or "270" (seconds) in milliseconds; null when it's none of them. */
export function readLength(text: string): number | null {
  const t = text.trim();
  if (!/^\d+(?::[0-5]?\d){0,2}$/.test(t)) return null;
  return t.split(":").reduce((sum, part) => sum * 60 + Number(part), 0) * 1000;
}

export function writeLength(ms: number): string {
  const s = Math.round(ms / 1000);
  const two = (n: number) => String(n).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${two(Math.floor((s % 3600) / 60))}:${two(s % 60)}` : `${Math.floor(s / 60)}:${two(s % 60)}`;
}

export const SIZE_UNITS = [
  { id: "mb", label: "MB", bytes: 1024 ** 2 },
  { id: "gb", label: "GB", bytes: 1024 ** 3 },
  { id: "tb", label: "TB", bytes: 1024 ** 4 },
] as const;

/** The largest unit a size is a round number of (to two places). */
export function sizeUnit(bytes: number): (typeof SIZE_UNITS)[number] {
  return [...SIZE_UNITS].reverse().find((u) => bytes >= u.bytes && Number.isInteger(Math.round((bytes / u.bytes) * 1e6) / 1e4)) ?? SIZE_UNITS[0];
}

/** The day a week starts on, for any day in it. */
export function startOfWeek(day: string, weekStarts: string): string {
  const d = new Date(`${day}T00:00:00Z`);
  const back = (d.getUTCDay() - (weekStarts === "sunday" ? 0 : 1) + 7) % 7;
  return new Date(d.getTime() - back * 86_400_000).toISOString().slice(0, 10);
}

/** "12.5" or "12,5" as a number; null when it isn't one. */
export function readNumber(text: string): number | null {
  const t = text.trim().replace(",", ".");
  return /^-?\d+(\.\d+)?$/.test(t) ? Number(t) : null;
}
