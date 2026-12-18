import { createRequire } from "node:module";
import { render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import type { ChartData, ChartPoint } from "@/lib/insights/chart";
import { artists, bpmBins, changes, comparedTime, coverage, dailyTime, flows, gappyTime, genreMonths, named, profile, spans, steps, tempo, week, withPrevious, yearOfDays } from "@/lib/insights/chart/fixtures";
import { AreaChart, BarChart, CalendarHeatmap, type ChartProps, type ChartState, Donut, Heatmap, Histogram, histogramData, LineChart, Progress, RadarChart, RankingTable, Sankey, ScatterPlot, Sparkline, StackedBars, Stat, TimelineChart, Treemap } from "./index";

/** axe as the e2e suite has it (a dependency of @axe-core/playwright): the same rules, minus what needs a layout. */
const axe = createRequire(createRequire(import.meta.url).resolve("@axe-core/playwright"))("axe-core") as { run: (node: Element, options: object) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }> };

async function violations(node: Element): Promise<string[]> {
  const found = await axe.run(node, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"], rules: { "color-contrast": { enabled: false }, "target-size": { enabled: false } } });
  return found.violations.map((v) => `${v.id}: ${v.nodes[0]?.html.slice(0, 160)}`);
}

const one = (data: ChartData): ChartData => ({ ...data, series: data.series.slice(0, 1).map((s) => ({ ...s, points: s.points.slice(0, 1) })), total: undefined });
const none = (data: ChartData): ChartData => ({ ...data, series: data.series.map((s) => ({ ...s, points: [] })), total: undefined });
/** Every third value isn't known, with its own reason once. */
const holes = (data: ChartData): ChartData => ({ ...data, series: data.series.map((s) => ({ ...s, points: s.points.map((p, i) => (i % 3 === 1 ? { ...p, value: null, estimated: undefined, ...(i === 1 ? { missing: "Recorded since 1.15" } : {}) } : p)) })) });
/** The earlier period was three times as much. */
const fell = (data: ChartData): ChartData => ({ ...data, previousLabel: "October 2026", series: data.series.map((s) => ({ ...s, points: s.points.map((p) => ({ ...p, previous: (p.value ?? 0) * 3 })) })) });

interface Case {
  name: string;
  draw: (props: Omit<ChartProps, "title">) => ReactElement;
  normal: ChartData;
  huge: ChartData;
  /** Below zero, where the chart can show that; otherwise a fall against the earlier period. */
  negative: ChartData;
  missing?: ChartData;
  /** The most elements the drawing may have with 5,000 points. */
  most: number;
  /** What the chart says it did with 5,000 points. */
  says: RegExp;
}

const hourly: ChartData = { ...week(), axis: "time", bucket: "day", pointLabel: "Day", series: week().series.slice(0, 5).map((s, k) => ({ ...s, points: steps("2013-01-01", 1000, "day", (i) => ({ value: (i * (k + 3)) % 90 })) })) };
const bins5000 = histogramData(Array.from({ length: 5000 }, (_, i) => (i * 37) % 180), { rangeUnit: "bpm", rangeLabel: "Tempo", unit: "tracks", valueLabel: "Tracks" });
const trades: ChartData = { ...flows(), series: Array.from({ length: 50 }, (_, k) => ({ key: `s${k}`, label: `Source ${k}`, points: Array.from({ length: 100 }, (_, i) => ({ key: `q${i}`, label: `Quality ${i}`, value: ((i * 7 + k * 3) % 50) + 1 })) })) };
const manySpans: ChartData = { ...spans(), series: [{ key: "a", label: "Artists", points: named(Array.from({ length: 5000 }, (_, i) => `Artist ${i}`), (i) => ({ value: i, start: `20${String(10 + (i % 15)).padStart(2, "0")}-03-04`, end: `2026-0${1 + (i % 9)}-01` })) }] };
const manyFields: ChartData = { ...coverage(), series: [{ key: "a", label: "Fields", points: named(Array.from({ length: 5000 }, (_, i) => `Field ${i}`), (i) => ({ value: i, max: 5000 })) }] };
const spokes: ChartData = { ...profile(), series: [{ key: "a", label: "This year", points: named(Array.from({ length: 5000 }, (_, i) => `Trait ${i}`), (i) => ({ value: (i % 100) / 100 })) }] };

const CASES: Case[] = [
  { name: "LineChart", draw: (p) => <LineChart title="T" {...p} />, normal: genreMonths(), huge: dailyTime(5000), negative: changes(), missing: gappyTime(), most: 80, says: /Drawn from 400 of 5,000 values/ },
  { name: "AreaChart", draw: (p) => <AreaChart title="T" {...p} />, normal: genreMonths(), huge: dailyTime(5000), negative: changes(), missing: gappyTime(), most: 80, says: /Drawn from 400 of 5,000 values/ },
  { name: "BarChart, upright", draw: (p) => <BarChart title="T" {...p} />, normal: comparedTime(), huge: dailyTime(5000), negative: changes(), missing: gappyTime(), most: 500, says: /Each bar adds up a (quarter|month)/ },
  { name: "BarChart, lying", draw: (p) => <BarChart title="T" {...p} />, normal: artists(8), huge: artists(5000), negative: { ...artists(5), series: [{ ...artists(5).series[0], points: artists(5).series[0].points.map((p, i) => ({ ...p, value: i % 2 ? -p.value! : p.value })) }] }, most: 200, says: /4,985/ },
  { name: "StackedBars", draw: (p) => <StackedBars title="T" {...p} />, normal: genreMonths(), huge: hourly, negative: { ...genreMonths(6), series: genreMonths(6).series.map((s, k) => ({ ...s, points: s.points.map((p) => ({ ...p, value: k === 1 ? -p.value! : p.value })) })) }, most: 900, says: /Each bar adds up a month/ },
  { name: "Donut", draw: (p) => <Donut title="T" {...p} />, normal: artists(8), huge: artists(5000), negative: fell(artists(4)), most: 300, says: /Other is 4,993 smaller parts/ },
  { name: "ScatterPlot", draw: (p) => <ScatterPlot title="T" {...p} />, normal: tempo(60, 3), huge: tempo(5000), negative: { ...tempo(20), series: [{ ...tempo(20).series[0], points: tempo(20).series[0].points.map((p) => ({ ...p, value: p.value! - 0.5 })) }] }, most: 900, says: /5,000 points gathered into [\d,]+ dots/ },
  { name: "Histogram", draw: (p) => <Histogram title="T" rangeUnit="bpm" {...p} />, normal: bpmBins(), huge: bins5000, negative: fell(bpmBins()), most: 120, says: /spread over \d+ ranges/ },
  { name: "Heatmap", draw: (p) => <Heatmap title="T" {...p} />, normal: week(), huge: hourly, negative: fell(week()), most: 1500, says: /adds up a (month|quarter)/ },
  { name: "CalendarHeatmap", draw: (p) => <CalendarHeatmap title="T" {...p} />, normal: yearOfDays(), huge: dailyTime(5000), negative: fell(yearOfDays("2026-01-01", 60)), most: 5000, says: /12 earlier years aren’t drawn/ },
  { name: "Treemap", draw: (p) => <Treemap title="T" {...p} />, normal: artists(12), huge: artists(5000), negative: fell(artists(5)), most: 200, says: /Other is 4,976 smaller/ },
  { name: "RadarChart", draw: (p) => <RadarChart title="T" {...p} />, normal: profile(true), huge: spokes, negative: fell(profile()), most: 160, says: /The 12 largest of 5,000/ },
  { name: "Sankey", draw: (p) => <Sankey title="T" {...p} />, normal: flows(), huge: trades, negative: flows(), most: 250, says: /Other is [\d,]+ smaller ones/ },
  { name: "TimelineChart", draw: (p) => <TimelineChart title="T" {...p} />, normal: spans(), huge: manySpans, negative: spans(), missing: { ...spans(), series: [{ ...spans().series[0], points: spans().series[0].points.map((p, i) => (i % 3 === 1 ? { ...p, start: undefined, end: undefined, value: null } : p)) }] }, most: 320, says: /40 of 5,000 are drawn/ },
  { name: "RankingTable", draw: (p) => <RankingTable title="T" {...p} />, normal: withPrevious(artists(8)), huge: artists(5000), negative: fell(artists(5)), most: 260, says: /Plays by artist/ },
  { name: "Progress", draw: (p) => <Progress title="T" {...p} />, normal: coverage(), huge: manyFields, negative: fell(coverage()), most: 400, says: /Field 0/ },
];

const figure = () => screen.getByRole("figure");
/** Numbers that went wrong show up in the drawing as words. */
const broken = (node: Element) => node.innerHTML.match(/NaN|Infinity|undefined|\[object/g) ?? [];

it("the accessibility check sees what it should", async () => {
  const { container } = render(<div role="application" tabIndex={0}><button type="button" /></div>);
  expect(await violations(container)).toEqual([expect.stringMatching(/^button-name/)]);
});

describe.each(CASES)("$name", ({ draw, normal, huge, negative, missing, most, says }) => {
  it("draws ordinary data with a name, a sentence, and no accessibility violations", async () => {
    const { container } = render(draw({ data: normal }));
    expect(figure()).toHaveAccessibleName("T");
    expect(figure()).toHaveAttribute("data-state", "ready");
    const said = container.querySelector(".sr-only")!.textContent!;
    expect(said.length).toBeGreaterThan(20);
    expect(said).toMatch(/\.$/);
    expect(broken(container)).toEqual([]);
    expect(await violations(container)).toEqual([]);
  });

  it("draws a single point", async () => {
    const { container } = render(draw({ data: one(normal) }));
    expect(figure()).toHaveAttribute("data-state", "ready");
    expect(broken(container)).toEqual([]);
    expect(container.querySelectorAll("svg rect, svg path, svg circle, svg line, td").length).toBeGreaterThan(0);
    expect(await violations(container)).toEqual([]);
  });

  it("says so when there's nothing", async () => {
    const { container, rerender } = render(draw({ data: none(normal) }));
    expect(figure()).toHaveAttribute("data-state", "empty");
    expect(figure()).toHaveTextContent("Nothing in this period.");
    expect(screen.queryByText("Show as a table")).toBeNull();
    expect(await violations(container)).toEqual([]);
    rerender(draw({ data: { ...normal, series: [] }, emptyText: "No plays yet." }));
    expect(figure()).toHaveTextContent("No plays yet.");
  });

  it("draws less than everything from 5,000 points, and says what it did", () => {
    const { container } = render(draw({ data: huge }));
    expect(container.querySelectorAll("*").length).toBeLessThan(most);
    expect(container.querySelector(".sr-only")!.textContent).toMatch(says);
    expect(broken(container)).toEqual([]);
  });

  it("draws values below zero or a fall", async () => {
    const { container } = render(draw({ data: negative }));
    expect(figure()).toHaveAttribute("data-state", "ready");
    expect(broken(container)).toEqual([]);
    expect(await violations(container)).toEqual([]);
  });

  it("keeps what isn't known apart from zero", async () => {
    const { container } = render(draw({ data: missing ?? holes(normal) }));
    expect(broken(container)).toEqual([]);
    expect(container.textContent).toMatch(/not recorded|Not recorded|Recorded since 1\.15|isn’t known|aren’t drawn|missing|left out/);
    expect(await violations(container)).toEqual([]);
  });

  it("keeps its place through loading, failing and too little data", async () => {
    const retry = vi.fn();
    const state = (s: ChartState, data: ChartData | null = null) => draw({ data, state: s, height: 240 });
    const { container, rerender } = render(state({ kind: "loading" }));
    const body = () => container.querySelector<HTMLElement>("[data-chart-body]")!;
    expect(body().style.minHeight || body().style.height).toBe("240px");
    expect(screen.getByRole("status")).toHaveTextContent("Loading T");
    expect(figure()).toHaveAttribute("aria-busy", "true");
    rerender(state({ kind: "error", error: new Error("The server is away."), onRetry: retry }));
    expect(within(screen.getByRole("alert")).getByText("Couldn’t load this")).toBeVisible();
    screen.getByRole("button", { name: "Try again" }).click();
    expect(retry).toHaveBeenCalledOnce();
    expect(body().style.minHeight).toBe("240px");
    rerender(state({ kind: "not_enough", why: "Needs 20 plays; this period has 6." }, normal));
    expect(figure()).toHaveTextContent("Not enough data");
    expect(figure()).toHaveTextContent("Needs 20 plays; this period has 6.");
    rerender(state({ kind: "stale", since: "2026-11-18T08:00:00Z", onRetry: retry }, normal));
    expect(screen.getByRole("status")).toHaveTextContent(/Out of date: from/);
    expect(container.querySelector("time")).toHaveAttribute("datetime", "2026-11-18T08:00:00Z");
    expect(await violations(container)).toEqual([]);
  });
});

describe("Stat", () => {
  it("writes the value, the change in words and what it was", async () => {
    const { container } = render(<Stat label="Listening time" unit="ms" value={36 * 60_000} previous={72 * 60_000} previousLabel="October 2026" />);
    expect(container).toHaveTextContent("36 min");
    expect(container).toHaveTextContent("Down 50%from 1 h 12 min, October 2026");
    expect(await violations(container)).toEqual([]);
  });

  it("tells a zero from a value that isn't there, and an estimate from a count", () => {
    const { container, rerender } = render(<Stat label="Plays" unit="plays" value={0} />);
    expect(container).toHaveTextContent("0 plays");
    rerender(<Stat label="Plays" unit="plays" value={null} missing="Recorded since 1.15" />);
    expect(container).toHaveTextContent("Recorded since 1.15");
    rerender(<Stat label="Plays" unit="plays" value={4} estimated note="Known for 4 of 9 plays" />);
    expect(container).toHaveTextContent("Estimated · Known for 4 of 9 plays");
    rerender(<Stat label="Plays" unit="plays" value={9} previous={0} previousLabel="2025" />);
    expect(container).toHaveTextContent("Newnone in 2025");
    rerender(<Stat label="Plays" unit="plays" value={9} previous={5} previousLabel="2025" percentages={false} />);
    expect(container).toHaveTextContent("Up 4 plays");
  });

  it("has every state, and opens what's behind it", async () => {
    const open = vi.fn();
    const { container, rerender } = render(<Stat label="Plays" unit="plays" value={4} onSelect={open} />);
    screen.getByRole("button", { name: /4 plays/ }).click();
    expect(open).toHaveBeenCalledOnce();
    rerender(<Stat label="Plays" unit="plays" value={null} state={{ kind: "loading" }} />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading Plays");
    rerender(<Stat label="Plays" unit="plays" value={null} state={{ kind: "error", error: new Error("Away") }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t load this.");
    rerender(<Stat label="Plays" unit="plays" value={4} state={{ kind: "not_enough", why: "Needs 20 plays." }} />);
    expect(container).not.toHaveTextContent("4 plays");
    expect(container).toHaveTextContent("Needs 20 plays.");
    rerender(<Stat label="Plays" unit="plays" value={4} state={{ kind: "stale", since: "2026-11-18T08:00:00Z" }} />);
    expect(container).toHaveTextContent("Out of date: from");
    expect(await violations(container)).toEqual([]);
  });
});

describe("Sparkline", () => {
  const points = (n: number, make: (i: number) => number | null): ChartPoint[] => Array.from({ length: n }, (_, i) => ({ key: String(i), label: `Week ${i + 1}`, value: make(i) }));

  it("has a name when it stands alone and is decoration beside its number", async () => {
    const { container, rerender } = render(<Sparkline points={points(12, (i) => i + 1)} unit="plays" label="Plays, last 12 weeks" />);
    expect(screen.getByRole("img")).toHaveAccessibleName("Plays, last 12 weeks: 12 values, last Week 12 12 plays, highest 12 plays");
    expect(await violations(container)).toEqual([]);
    rerender(<Sparkline points={points(12, (i) => i + 1)} unit="plays" />);
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("draws one point, none, gaps, values below zero and 5,000 points", () => {
    for (const data of [points(1, () => 5), points(0, () => 0), points(3, () => null), points(9, (i) => (i % 3 ? i : null)), points(9, (i) => i - 4), points(5000, (i) => i % 70)]) {
      const { container, unmount } = render(<Sparkline points={data} unit="plays" label="Plays" />);
      expect(broken(container)).toEqual([]);
      expect(container.querySelectorAll("*").length).toBeLessThan(20);
      expect((container.querySelector("path")?.getAttribute("d") ?? "").length).toBeLessThan(3000);
      unmount();
    }
  });
});
