import { describe, expect, it } from "vitest";
import { dimensionColumn, insightsResult, metricColumn, row } from "../fixtures";
import { daysText, spanText } from "./periods";
import { asPage, asReport, automaticText, countedDifferently, listsTracks, reportOf } from "./report";
import type { DashboardConfig, Widget } from "./types";

const widget = (id: string): Widget => ({ id, type: "stat", title: "", preset: "plays", size: { w: 1, h: 1 } });

describe("A report's definition beside a dashboard's", () => {
  it("is the same widgets, as one section and back", () => {
    const config = { widgets: [widget("a"), widget("b")], compare: "previous" as const };
    expect(asPage(config)).toEqual({ compare: "previous", sections: [{ title: "", widgets: config.widgets }] });
    expect(asReport(asPage(config))).toEqual(config);
    expect(asReport({ sections: [{ title: "", widgets: [] }], period: null, filters: null })).toEqual({ widgets: [] });
  });
  it("of a dashboard says its section names as headings, unless that's too many widgets", () => {
    const config: DashboardConfig = { sections: [{ title: "", widgets: [widget("a")] }, { title: " What I **play** ", widgets: [widget("b")] }, { title: "Empty", widgets: [] }], period: { preset: "last_week" } };
    const made = reportOf(config);
    expect(made.period).toEqual({ preset: "last_week" });
    expect(made.widgets.map((w) => w.type)).toEqual(["stat", "text", "stat"]);
    expect(made.widgets[1].options?.text).toBe("## What I **play**");
    expect(new Set(made.widgets.map((w) => w.id)).size).toBe(3);
    const full: DashboardConfig = { sections: [{ title: "Many", widgets: Array.from({ length: 40 }, (_, i) => widget(`w${i}`)) }] };
    expect(reportOf(full).widgets).toHaveLength(40);
  });
  it("says what it's about without a period of its own", () => {
    expect(automaticText({ preset: "last_week" })).toBe("what had just ended when it’s made, so now last week");
    expect(automaticText({ preset: "last_30" })).toBe("the last 30 days before it’s made");
  });
});

describe("What was made", () => {
  it("can become a playlist when it lists tracks", () => {
    const tracks = insightsResult({ columns: [dimensionColumn("track", "Track", { entity: "track" }), metricColumn("plays", "Plays")], rows: [row({ track: ["t1", "One"] }, { plays: 3 })] });
    expect(listsTracks(tracks)).toBe(true);
    expect(listsTracks({ ...tracks, rows: [] })).toBe(false);
    expect(listsTracks(null)).toBe(false);
  });
  it("says when things are counted differently since", () => {
    expect(countedDifferently({ calculation_version: 1, current_calculation_version: 2 })).toBe(true);
    expect(countedDifferently({ calculation_version: 2, current_calculation_version: 2 })).toBe(false);
  });
  it("says its days, as far as the name of the period doesn't", () => {
    expect(daysText("2026-12-07", "2026-12-13")).toBe("7 to 13 December 2026");
    expect(daysText("2026-11-30", "2026-12-06")).toBe("30 November to 6 December 2026");
    expect(daysText("2025-12-29", "2026-01-04")).toBe("29 December 2025 to 4 January 2026");
    expect(daysText("2026-12-07", "2026-12-07")).toBe("7 December 2026");
    expect(spanText({ label: "Last week", from: "2026-12-07", to: "2026-12-13" })).toBe("Last week, 7 to 13 December 2026");
    expect(spanText({ label: "November 2026", from: "2026-11-01", to: "2026-11-30" })).toBe("November 2026");
  });
});
