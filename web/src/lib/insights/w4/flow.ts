/**
 * Sonara Insights (Phase 43, 58.46) for Sonara Flow's editor: which report or dashboard a step is about, which parts and
 * numbers it has, and what later steps can use of it: `{{nodes.make.report.w1.plays}}`.
 * Not desktop-synced; no `next/*` imports.
 */
import { type CatalogIndex, nodeTitle, upstreamOf } from "@/lib/flow/editor/graph";
import { formatPath, type VariableSuggestion } from "@/lib/flow/editor/variables";
import type { FlowGraph, FlowNode } from "@/lib/flow/types";
import type { DatasetInfo } from "../types";
import { widgetTitle } from "./dashboard";
import type { Widget, WidgetPreset } from "./types";

export interface NumberSource {
  kind: "report" | "dashboard";
  id: string;
}

export interface NumberPart {
  id: string;
  title: string;
  metrics: { key: string; label: string }[];
  /** Whether it lists tracks, so a playlist can be made of it. */
  tracks: boolean;
}

export const CARD_STEP = "action.insights.card";
const MAKE_REPORT = "action.insights.run_report";
const KEEP_DASHBOARD = "action.insights.dashboard_snapshot";
const NUMBER = "condition.insights.report_number";
const EXPORT = "action.insights.export";
const PLAYLIST = "action.insights.playlist_from_report";

const PARTS: Record<string, readonly string[]> = { [NUMBER]: ["widget", "metric"], [EXPORT]: ["widget"], [PLAYLIST]: ["widget"] };

/** A text of a step that names a part of a report, or one of its numbers: chosen from a list. */
export const isPartField = (type: string | undefined, key: string): boolean => Boolean(type && PARTS[type]?.includes(key));

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const RUN_OF_STEP = /^\{\{\s*nodes(?:\.([A-Za-z_]\w*)|\[["']([^"']+)["']\])\.run_id\s*\}\}$/;

const source = (kind: NumberSource["kind"], id: unknown): NumberSource | null => (typeof id === "string" && ID.test(id) ? { kind, id } : null);

/** What a step makes numbers of; null: none, or only known when the workflow runs. */
export function madeBy(node: Pick<FlowNode, "type" | "config"> | undefined): NumberSource | null {
  if (node?.type === MAKE_REPORT) return source("report", node.config.report_id);
  if (node?.type === KEEP_DASHBOARD) return source("dashboard", node.config.dashboard_id);
  return null;
}

/** What a step reads numbers of, as far as the workflow says it. */
export function readBy(graph: Pick<FlowGraph, "nodes">, type: string, config: Record<string, unknown>): NumberSource | null {
  if (type === EXPORT && config.source === "dashboard") return source("dashboard", config.dashboard_id);
  const found = typeof config.run_id === "string" ? RUN_OF_STEP.exec(config.run_id.trim()) : null;
  const step = found?.[1] ?? found?.[2];
  return step === undefined ? null : madeBy(graph.nodes.find((n) => n.id === step));
}

/** Every report and dashboard the steps of a workflow make numbers of, each once. */
export function sourcesIn(graph: Pick<FlowGraph, "nodes">): NumberSource[] {
  const found = new Map<string, NumberSource>();
  for (const node of graph.nodes) {
    for (const s of [madeBy(node), PARTS[node.type] ? readBy(graph, node.type, node.config) : null]) if (s) found.set(s.id, s);
  }
  return [...found.values()];
}

/** The parts of a report that have numbers, with their names. */
export function partsOf(widgets: readonly Widget[], known: { presets?: readonly WidgetPreset[]; datasets?: readonly DatasetInfo[]; titles?: Readonly<Record<string, string>> }): NumberPart[] {
  return widgets.flatMap((widget) => {
    const query = widget.query ?? known.presets?.find((p) => p.key === widget.preset)?.query;
    if (!query) return [];
    const dataset = known.datasets?.find((d) => d.key === query.dataset);
    return [
      {
        id: widget.id,
        title: widgetTitle(widget, known),
        metrics: query.metrics.map((key) => ({ key, label: dataset?.metrics.find((m) => m.key === key)?.label ?? key })),
        tracks: (query.dimensions ?? []).some((key) => key === "track" || dataset?.dimensions.find((d) => d.key === key)?.entity === "track"),
      },
    ];
  });
}

/** What a step uses when no widget is chosen. */
export const withoutPart = (type: string): string => (type === PLAYLIST ? "The first list of tracks" : "Everything in it");

/** The parts a step can use: a playlist is only made of lists of tracks. */
export const partsFor = (type: string, parts: readonly NumberPart[]): readonly NumberPart[] => (type === PLAYLIST ? parts.filter((p) => p.tracks) : parts);

/** The numbers of reports that earlier steps make, for the list behind `{{`. */
export function reportVariables(graph: FlowGraph, index: CatalogIndex, nodeId: string | null, parts: ReadonlyMap<string, readonly NumberPart[]>): VariableSuggestion[] {
  const out: VariableSuggestion[] = [];
  const changes: VariableSuggestion[] = [];
  for (const id of nodeId ? upstreamOf(graph, nodeId) : []) {
    const node = graph.nodes.find((n) => n.id === id);
    const made = madeBy(node);
    // Without waiting for it, its numbers aren't there yet
    if (!node || !made || node.config.wait === false) continue;
    const title = nodeTitle(node, index.get(node.type));
    for (const part of parts.get(made.id) ?? []) {
      for (const metric of part.metrics) {
        const label = `${title}: ${part.title}, ${metric.label}`;
        out.push({ path: formatPath(["nodes", id, "report", part.id, metric.key]), type: "number", label, group: "Numbers of reports" });
        changes.push({ path: formatPath(["nodes", id, "report", part.id, `${metric.key}_percent`]), type: "number", label: `${label}: change in %`, group: "Numbers of reports" });
      }
    }
  }
  return [...out, ...changes];
}

/** Behind what earlier steps give, before the workflow's variables. */
export function withReportVariables(variables: VariableSuggestion[], numbers: VariableSuggestion[]): VariableSuggestion[] {
  if (numbers.length === 0) return variables;
  const at = variables.findLastIndex((v) => v.group === "Earlier steps") + 1;
  return [...variables.slice(0, at), ...numbers, ...variables.slice(at)];
}
