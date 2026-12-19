import { describe, expect, it } from "vitest";
import { indexCatalog } from "@/lib/flow/editor/graph";
import { nodeType } from "@/lib/flow/editor/test-catalog";
import { availableVariables } from "@/lib/flow/editor/variables";
import type { FlowGraph } from "@/lib/flow/types";
import { insightsVocabulary } from "../fixtures";
import { PRESETS, SONGS } from "./fixtures";
import { isPartField, partsFor, partsOf, readBy, reportVariables, sourcesIn, withReportVariables } from "./flow";

const REPORT = "01a28b7a-9f31-735c-a62f-eb032cd4fe26";
const PAGE = "01a28b7a-9f31-735c-a62f-eb032cd4fe27";
const node = (id: string, type: string, config: Record<string, unknown> = {}) => ({ id, type, config, position: { x: 0, y: 0 } });
const graph = (make: Record<string, unknown> = {}): FlowGraph =>
  ({
    nodes: [
      node("start", "trigger.manual"),
      node("make", "action.insights.run_report", { report_id: REPORT, ...make }),
      node("keep-it", "action.insights.dashboard_snapshot", { dashboard_id: PAGE }),
      node("check", "condition.insights.report_number", { run_id: "{{ nodes.make.run_id }}" }),
    ],
    edges: [
      { id: "1", source: "start", source_port: "out", target: "make", target_port: "in" },
      { id: "2", source: "make", source_port: "out", target: "check", target_port: "in" },
    ],
    groups: [],
    notes: [],
    variables: [],
  }) as unknown as FlowGraph;
const index = indexCatalog({ nodes: [nodeType("trigger.manual", "trigger"), nodeType("action.insights.run_report", "action", { label: "Make a report", produces: [{ path: "run_id", type: "text", label: "Run" }] })] });
const datasets = [SONGS, ...insightsVocabulary().datasets];

describe("A report in a workflow", () => {
  it("is the one the step before makes, also under a name with a dash", () => {
    expect(readBy(graph(), "condition.insights.report_number", { run_id: "{{nodes.make.run_id}}" })).toEqual({ kind: "report", id: REPORT });
    expect(readBy(graph(), "action.insights.export", { source: "report", run_id: '{{ nodes["keep-it"].run_id }}' })).toEqual({ kind: "dashboard", id: PAGE });
    expect(readBy(graph(), "action.insights.export", { source: "dashboard", dashboard_id: PAGE, run_id: "{{nodes.make.run_id}}" })).toEqual({ kind: "dashboard", id: PAGE });
  });
  it("isn't known when the trigger brings it, or a value chooses it", () => {
    expect(readBy(graph(), "condition.insights.report_number", { run_id: "{{trigger.run_id}}" })).toBeNull();
    expect(readBy(graph({ report_id: "{{trigger.report_id}}" }), "condition.insights.report_number", { run_id: "{{nodes.make.run_id}}" })).toBeNull();
    expect(readBy(graph(), "condition.insights.report_number", {})).toBeNull();
  });
  it("is asked for once", () => {
    expect(sourcesIn(graph())).toEqual([
      { kind: "report", id: REPORT },
      { kind: "dashboard", id: PAGE },
    ]);
    expect(isPartField("condition.insights.report_number", "metric")).toBe(true);
    expect(isPartField("action.insights.export", "metric")).toBe(false);
    expect(isPartField(undefined, "widget")).toBe(false);
  });
});

describe("What a report has", () => {
  const parts = partsOf(
    [
      { id: "w-1", type: "stat", title: "", preset: PRESETS[0].key },
      { id: "w2", type: "table", title: "Best", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["track"] } },
      { id: "t", type: "text", title: "Words" },
    ],
    { presets: PRESETS, datasets },
  );
  it("is its widgets with numbers, by name", () => {
    expect(parts.map((p) => [p.id, p.title])).toEqual([
      ["w-1", PRESETS[0].title],
      ["w2", "Best"],
    ]);
    expect(parts[1].metrics).toEqual([{ key: "tracks", label: "Tracks" }]);
  });
  it("makes a playlist only of tracks", () => {
    expect(partsFor("action.insights.playlist_from_report", parts).map((p) => p.id)).toEqual(["w2"]);
    expect(partsFor("action.insights.export", parts)).toHaveLength(2);
  });
  it("can be used by later steps, and is listed before the workflow's own values", () => {
    const known = new Map([[REPORT, parts.slice(1)]]);
    const numbers = reportVariables(graph(), index, "check", known);
    expect(numbers.map((v) => [v.path, v.label])).toEqual([
      ["nodes.make.report.w2.tracks", "Make a report: Best, Tracks"],
      ["nodes.make.report.w2.tracks_percent", "Make a report: Best, Tracks: change in %"],
    ]);
    expect(reportVariables(graph(), index, "check", new Map([[REPORT, parts.slice(0, 1)]]))[0].path).toMatch(/^nodes\.make\.report\["w-1"\]\./);
    const all = withReportVariables(availableVariables(graph(), index, "check"), numbers).map((v) => v.group);
    expect(all.indexOf("Numbers of reports")).toBe(all.lastIndexOf("Earlier steps") + 1);
    expect(reportVariables(graph(), index, "make", known)).toEqual([]);
    expect(reportVariables(graph({ wait: false }), index, "check", known)).toEqual([]);
  });
});
