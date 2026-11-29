/**
 * The rule builder (spec §49.3, "a simpler rule-builder interface"): When (one trigger) → Only if (an optional
 * condition tree) → Then (actions in order). A rule is stored as a normal graph — trigger → `logic.if` (when there are
 * conditions, on its `true` port) → actions chained through `out` → `in` — and a graph of exactly that shape can be
 * edited as a rule again.
 */
import type { FlowCondition, FlowEdge, FlowGraph, FlowNode, FlowNodeType, FlowVariable } from "../types";
import { countComparisons, normalizeCondition } from "./condition";
import { type CatalogIndex, DEFAULT_NODE_SIZE, type IdFactory, defaultConfig, isTriggerNode, type SizeOf } from "./graph";
import { autoArrange } from "./layout";

export const IF_TYPE = "logic.if";
export const WAIT_TYPE = "logic.wait";

export interface RuleStep {
  /** The node id when the step came from a graph (kept so results and references survive a round trip). */
  id?: string;
  type: string;
  config: Record<string, unknown>;
  label?: string | null;
}

export interface RuleModel {
  trigger: RuleStep | null;
  /** The "Only if" tree; null or an empty group means "always". */
  condition: FlowCondition | null;
  /** The id of the `logic.if` node the condition came from, if any. */
  conditionId?: string;
  actions: RuleStep[];
  /** Graph variables pass through untouched. */
  variables?: FlowVariable[];
}

export function emptyRule(): RuleModel {
  return { trigger: null, condition: null, actions: [] };
}

/** Node types the rule's "Then" list offers: actions, and a plain Wait between them. */
export function isRuleStepType(nt: FlowNodeType | undefined, type: string): boolean {
  if (type === WAIT_TYPE) return true;
  return nt?.category === "action";
}

/** The key of the `logic.if` field holding the condition tree (the catalogue decides; `condition` otherwise). */
export function conditionFieldKey(ifType: FlowNodeType | undefined): string {
  return ifType?.fields.find((f) => f.type === "condition")?.key ?? "condition";
}

export function stepFromType(nt: FlowNodeType): RuleStep {
  return { type: nt.type, config: defaultConfig(nt) };
}

function hasConditions(condition: FlowCondition | null): condition is FlowCondition {
  return condition !== null && countComparisons(condition) > 0;
}

/** Builds the graph for a rule, arranged left to right. Steps keep their ids when they have them. */
export function ruleToGraph(rule: RuleModel, index: CatalogIndex, newId: IdFactory, sizeOf: SizeOf = () => DEFAULT_NODE_SIZE): FlowGraph {
  const nodes: FlowNode[] = [];
  const edges: FlowEdge[] = [];
  const node = (step: RuleStep): FlowNode => ({
    id: step.id ?? newId("n"),
    type: step.type,
    label: step.label ?? null,
    position: { x: 0, y: 0 },
    config: step.config,
    group: null,
    disabled: false,
  });
  const link = (source: string, sourcePort: string, target: string) => edges.push({ id: newId("e"), source, source_port: sourcePort, target, target_port: "in" });

  let previous: { id: string; port: string } | null = null;
  if (rule.trigger) {
    const t = node(rule.trigger);
    nodes.push(t);
    previous = { id: t.id, port: index.get(t.type)?.outputs[0]?.id ?? "out" };
  }
  if (hasConditions(rule.condition)) {
    const ifType = index.get(IF_TYPE);
    const n = node({ id: rule.conditionId, type: IF_TYPE, config: { [conditionFieldKey(ifType)]: rule.condition } });
    nodes.push(n);
    if (previous) link(previous.id, previous.port, n.id);
    previous = { id: n.id, port: "true" };
  }
  for (const step of rule.actions) {
    const n = node(step);
    nodes.push(n);
    if (previous) link(previous.id, previous.port, n.id);
    previous = { id: n.id, port: "out" };
  }
  const graph: FlowGraph = { schema: 1, nodes, edges, groups: [], notes: [], variables: rule.variables ?? [] };
  return autoArrange(graph, sizeOf);
}

export type RuleReading = { rule: RuleModel; reason: null } | { rule: null; reason: string };

/**
 * Reads a graph back as a rule when it has exactly the rule shape; otherwise explains why the rule form can't show it
 * (the editor shows that next to the hidden "Edit as rule" option).
 */
export function readRule(graph: FlowGraph, index: CatalogIndex): RuleReading {
  const no = (reason: string): RuleReading => ({ rule: null, reason });
  if (graph.groups.length > 0) return no("It uses groups, which the rule form doesn’t show.");
  if (graph.notes.length > 0) return no("It has notes, which the rule form doesn’t show.");
  if (graph.nodes.some((n) => n.disabled)) return no("Some steps are turned off; the rule form has no switch for that.");
  const triggers = graph.nodes.filter((n) => isTriggerNode(n, index));
  if (triggers.length !== 1) return no(triggers.length === 0 ? "It has no trigger." : "It has more than one trigger.");

  const outgoing = (id: string) => graph.edges.filter((e) => e.source === id);
  const incoming = (id: string) => graph.edges.filter((e) => e.target === id);
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const trigger = triggers[0];
  const rule: RuleModel = { trigger: { id: trigger.id, type: trigger.type, config: trigger.config, label: trigger.label }, condition: null, actions: [], variables: graph.variables };
  const visited = new Set<string>([trigger.id]);

  let current: FlowNode = trigger;
  let first = true;
  for (;;) {
    const out = outgoing(current.id);
    if (out.length === 0) break;
    if (out.length > 1) return no("It branches: a step leads to more than one next step.");
    const edge = out[0];
    const next = byId.get(edge.target);
    if (!next || visited.has(next.id)) return no("Its connections don’t form a single line.");
    if (incoming(next.id).length !== 1) return no("Some steps are reached in more than one way.");
    if (edge.target_port !== "in") return no("Its connections don’t form a single line.");
    if (current.type === IF_TYPE) {
      if (edge.source_port !== "true") return no("Its condition continues on “false”, which the rule form doesn’t show.");
    } else if (current.id !== trigger.id && edge.source_port !== "out") {
      return no(`A step continues from its “${edge.source_port}” output, which the rule form doesn’t show.`);
    }
    visited.add(next.id);
    if (next.type === IF_TYPE) {
      if (!first) return no("Its condition isn’t right after the trigger.");
      const key = conditionFieldKey(index.get(IF_TYPE));
      const extraKeys = Object.keys(next.config).filter((k) => k !== key);
      if (extraKeys.length > 0) return no("Its condition step has settings the rule form doesn’t show.");
      rule.condition = normalizeCondition(next.config[key]);
      rule.conditionId = next.id;
    } else if (isRuleStepType(index.get(next.type), next.type)) {
      rule.actions.push({ id: next.id, type: next.type, config: next.config, label: next.label });
    } else {
      return no(`It uses “${index.get(next.type)?.label ?? next.type}”, which isn’t an action.`);
    }
    first = false;
    current = next;
  }
  if (visited.size !== graph.nodes.length) return no("Some steps aren’t connected to the trigger in a single line.");
  return { rule, reason: null };
}
