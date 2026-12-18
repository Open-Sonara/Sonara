import { describe, expect, it } from "vitest";
import type { InsightsResult } from "../types";
import offered from "./chart-types.json";
import answers from "./engine-answers.json";
import { chartTypesFor, fromResult } from "./from-result";
import type { ChartType } from "./types";
import { formatValue, NOT_RECORDED, unitOf } from "./units";

/**
 * Answers of the real query engine, written by `server/tests/integration/test_insights_render_answers.py`, which also
 * fails when the engine's answers get another shape than these.
 */
const engine = answers as unknown as Record<string, InsightsResult>;

const fitting = (name: string): ChartType[] => chartTypesFor(engine[name]).filter((t) => t.ok).map((t) => t.type);

describe("what the engine answers can be drawn", () => {
  it.each(Object.keys(engine))("%s: each type fits or says in a sentence why not", (name) => {
    const types = chartTypesFor(engine[name]);
    expect(types.some((t) => t.ok)).toBe(true);
    for (const { ok, reason } of types) if (!ok) expect(reason).toMatch(/^[A-Z][^\n]+\.$/);
  });

  it.each(Object.keys(engine))("%s: every number has a unit the website can write", (name) => {
    for (const column of engine[name].columns.filter((c) => c.kind === "metric")) {
      expect(unitOf(column.unit)).not.toBe("");
      expect(formatValue(1, column.unit ?? "count")).not.toBe(NOT_RECORDED);
    }
  });

  it("offers the charts people expect", () => {
    expect(fitting("days")).toEqual(expect.arrayContaining(["line", "bar", "calendar", "table"]));
    expect(fitting("ranking")).toEqual(expect.arrayContaining(["bar", "donut", "treemap", "table"]));
    expect(fitting("days and hours")).toContain("heatmap");
    expect(fitting("ranges")).toContain("histogram");
    expect(fitting("number")).toContain("stat");
  });

  it("offers what the server lets people save (`server/tests/unit/test_insights_widgets.py` reads the same list)", () => {
    expect(Object.fromEntries(Object.keys(engine).map((name) => [name, fitting(name)]))).toEqual(offered);
  });

  it("doesn't offer a donut where the parts don't make a whole", () => {
    expect(fitting("overlapping rows")).not.toContain("donut");
    expect(fitting("rate")).not.toContain("donut");
  });

  it("keeps the engine's days, with its zeros and gaps", () => {
    const made = fromResult(engine["days"], { type: "line" });
    if (!made.ok) throw new Error(made.reason);
    expect(made.data.series[0].points).toHaveLength(engine["days"].rows.length);
    expect(made.data.series[0].points.map((p) => p.value)).toEqual(engine["days"].rows.map((r) => r.values.plays.value));
  });

  it("says when a week or a month is only partly in the period", () => {
    const notes = (name: string) => {
      const made = fromResult(engine[name], { type: "line" });
      return made.ok ? (made.data.notes ?? []) : [];
    };
    expect(notes("weeks")).toContain("The first and the last week are only partly in this period"); // Tue, Feb 17 to Wed, Mar 18
    expect(notes("listening months")).toContain("The last month isn't over yet");
    expect(notes("days").join()).not.toContain("partly");
  });

  it("puts the period before beside the days it's compared with", () => {
    const made = fromResult(engine["days compared"], { type: "line" });
    if (!made.ok) throw new Error(made.reason);
    expect(made.data.series[0].points.some((p) => typeof p.previous === "number")).toBe(true);
  });
});
