/**
 * What an expression may reference at a given node (contract §5 scope roots), for the `{{` autocomplete, plus the
 * small text helpers that find and complete the expression around the caret.
 */
import type { FlowCatalog, FlowGraph, FlowValueType } from "../types";
import { type CatalogIndex, isTriggerNode, nodeTitle, reaches, upstreamOf } from "./graph";

export type VariableType = FlowValueType | "any";

export type VariableGroup = "Trigger" | "Earlier steps" | "Numbers of reports" | "Variables" | "Loop" | "Execution" | "Owner" | "System";

export interface VariableSuggestion {
  path: string;
  type: VariableType;
  label: string;
  group: VariableGroup;
}

const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** Joins path segments, quoting the ones that aren't plain names: `nodes["my-node"].added`. */
export function formatPath(segments: string[]): string {
  let out = "";
  for (const seg of segments) {
    if (IDENT.test(seg)) out += out ? `.${seg}` : seg;
    else out += `[${JSON.stringify(seg)}]`;
  }
  return out;
}

/** True when `nodeId` runs inside a For Each's `item` path (so `item` and `index` are in scope). */
export function insideForEach(graph: FlowGraph, nodeId: string): boolean {
  const upstream = new Set(upstreamOf(graph, nodeId));
  return graph.nodes.some(
    (n) => n.type === "logic.foreach" && upstream.has(n.id) && graph.edges.some((e) => e.source === n.id && e.source_port === "item" && reaches(graph.edges, e.target, nodeId)),
  );
}

const EXECUTION: VariableSuggestion[] = [
  { path: "execution.id", type: "text", label: "Execution id", group: "Execution" },
  { path: "execution.started_at", type: "date", label: "Started at", group: "Execution" },
  { path: "execution.workflow.name", type: "text", label: "Workflow name", group: "Execution" },
  { path: "execution.workflow.id", type: "text", label: "Workflow id", group: "Execution" },
  { path: "execution.test", type: "boolean", label: "Is a test run", group: "Execution" },
  { path: "now", type: "date", label: "Current time", group: "Execution" },
];

const OWNER: VariableSuggestion[] = [
  { path: "user.id", type: "text", label: "Owner id (empty for system workflows)", group: "Owner" },
  { path: "user.name", type: "text", label: "Owner name", group: "Owner" },
  { path: "user.username", type: "text", label: "Owner username", group: "Owner" },
];

/** Everything referenceable at `nodeId`: trigger output, upstream nodes only, variables, loop values and globals. */
export function availableVariables(graph: FlowGraph, index: CatalogIndex, nodeId: string | null, catalog?: Pick<FlowCatalog, "fields"> | null): VariableSuggestion[] {
  const out: VariableSuggestion[] = [];
  const seen = new Set<string>();
  const add = (s: VariableSuggestion) => {
    if (seen.has(s.path)) return;
    seen.add(s.path);
    out.push(s);
  };

  for (const node of graph.nodes) {
    if (!isTriggerNode(node, index)) continue;
    const nt = index.get(node.type);
    for (const p of nt?.produces ?? []) add({ path: formatPath(["trigger", ...p.path.split(".")]), type: p.type, label: p.label, group: "Trigger" });
  }

  const upstream = nodeId ? upstreamOf(graph, nodeId) : [];
  const upstreamSet = new Set(upstream);
  for (const id of upstream) {
    const node = graph.nodes.find((n) => n.id === id);
    if (!node || isTriggerNode(node, index)) continue;
    const nt = index.get(node.type);
    const title = nodeTitle(node, nt);
    add({ path: formatPath(["nodes", id]), type: "object", label: `${title}: whole output`, group: "Earlier steps" });
    for (const p of nt?.produces ?? []) add({ path: formatPath(["nodes", id, ...p.path.split(".")]), type: p.type, label: `${title}: ${p.label}`, group: "Earlier steps" });
  }

  for (const v of graph.variables) add({ path: formatPath(["vars", v.name]), type: v.type, label: v.description || "Workflow variable", group: "Variables" });
  for (const node of graph.nodes) {
    if (node.type !== "variable.set" || !upstreamSet.has(node.id)) continue;
    const name = node.config.name;
    if (typeof name === "string" && IDENT.test(name)) add({ path: formatPath(["vars", name]), type: "any", label: `Set by ${nodeTitle(node, index.get(node.type))}`, group: "Variables" });
  }

  if (nodeId && insideForEach(graph, nodeId)) {
    add({ path: "item", type: "any", label: "The current item", group: "Loop" });
    add({ path: "index", type: "number", label: "Position of the current item (from 0)", group: "Loop" });
  }

  EXECUTION.forEach(add);
  OWNER.forEach(add);
  for (const f of catalog?.fields ?? []) if (f.id.startsWith("system.")) add({ path: f.id, type: f.type, label: f.label, group: "System" });
  return out;
}

// --- filters -----------------------------------------------------------------------------------------------------

/** What the known filters do and whether they take an argument (the catalogue sends names only). */
export const FILTER_HINTS: Record<string, { hint: string; arg?: string }> = {
  lower: { hint: "lower case" },
  upper: { hint: "upper case" },
  trim: { hint: "remove spaces at both ends" },
  length: { hint: "number of characters or items" },
  default: { hint: "a fallback when empty", arg: "'fallback'" },
  join: { hint: "join a list into text", arg: "', '" },
  first: { hint: "first item" },
  last: { hint: "last item" },
  round: { hint: "round a number", arg: "0" },
  truncate: { hint: "shorten text", arg: "40" },
  date: { hint: "format a date", arg: "'%Y-%m-%d'" },
  number: { hint: "convert to a number" },
  text: { hint: "convert to text" },
  bool: { hint: "convert to true or false" },
  unique: { hint: "remove repeated items" },
  sort: { hint: "sort a list" },
};

// --- the expression around the caret -----------------------------------------------------------------------------

export interface CompletionContext {
  mode: "variable" | "filter";
  /** What's typed so far (filters the list). */
  query: string;
  /** The range the chosen suggestion replaces. */
  from: number;
  to: number;
  /** Whether `}}` already follows (so we don't add another). */
  closed: boolean;
}

/** The open `{{ … ` expression at the caret, if any. */
export function completionContext(text: string, caret: number): CompletionContext | null {
  const before = text.slice(0, caret);
  const open = before.lastIndexOf("{{");
  if (open < 0) return null;
  if (before.lastIndexOf("}}") > open) return null;
  const inside = before.slice(open + 2);
  const after = text.slice(caret);
  const nextClose = after.indexOf("}}");
  const nextOpen = after.indexOf("{{");
  const closed = nextClose >= 0 && (nextOpen < 0 || nextClose < nextOpen);
  // The token being typed ends at the caret; it may run on to the next space, pipe or `}}`.
  const tail = /^[^\s|}]*/.exec(after)?.[0] ?? "";
  const pipe = inside.lastIndexOf("|");
  if (pipe >= 0) {
    const raw = inside.slice(pipe + 1);
    const lead = raw.length - raw.trimStart().length;
    return { mode: "filter", query: raw.trim(), from: open + 2 + pipe + 1 + lead, to: caret + tail.length, closed };
  }
  const lead = inside.length - inside.trimStart().length;
  return { mode: "variable", query: inside.trim(), from: open + 2 + lead, to: caret + tail.length, closed };
}

/**
 * Inserts a suggestion at the context's range: a variable becomes `{{ path }}` (adding the spaces and the closing
 * braces when missing), a filter `name` or `name(arg)`. Returns the new text and where the caret goes.
 */
export function applyCompletion(text: string, ctx: CompletionContext, value: string): { text: string; caret: number } {
  let head = text.slice(0, ctx.from);
  let tail = text.slice(ctx.to);
  if (ctx.mode === "variable" ? head.endsWith("{{") : !head.endsWith(" ")) head += " ";
  if (!ctx.closed) {
    const insert = `${value} }}`;
    return { text: head + insert + tail, caret: head.length + insert.length };
  }
  const trimmed = tail.trimStart();
  if (trimmed.startsWith("}}")) {
    tail = ` ${trimmed}`;
    // A finished variable: jump past the closing braces. After a filter, stay put (more filters may follow).
    return { text: head + value + tail, caret: head.length + value.length + (ctx.mode === "variable" ? 3 : 0) };
  }
  return { text: head + value + tail, caret: head.length + value.length };
}

/** The text to insert for a filter: `lower`, or `default('fallback')`. */
export function filterInsertText(name: string): string {
  const arg = FILTER_HINTS[name]?.arg;
  return arg ? `${name}(${arg})` : name;
}

/** Ranks suggestions for a query: prefix matches on the path first, then anything containing it (path or label). */
export function filterSuggestions(list: VariableSuggestion[], query: string, limit = 50): VariableSuggestion[] {
  const q = query.trim().toLowerCase();
  if (!q) return list.slice(0, limit);
  const starts: VariableSuggestion[] = [];
  const contains: VariableSuggestion[] = [];
  for (const s of list) {
    const path = s.path.toLowerCase();
    if (path.startsWith(q)) starts.push(s);
    else if (path.includes(q) || s.label.toLowerCase().includes(q)) contains.push(s);
  }
  return [...starts, ...contains].slice(0, limit);
}
