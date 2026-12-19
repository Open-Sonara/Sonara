import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ChartData, ChartSelection, InsightsResult } from "@/lib/insights/chart";
import { answer, artists, comparedTime, coverage, dailyTime, flows, gappyTime, genreMonths, tempo, week, withPrevious } from "@/lib/insights/chart/fixtures";
import { AreaChart, BarChart, CalendarHeatmap, Donut, Heatmap, LineChart, Progress, RadarChart, RankingTable, ResultChart, Sankey, ScatterPlot, StackedBars, Treemap } from "./index";
import { foldFlow } from "./sankey";

const plot = () => screen.getByRole("application");
const tooltip = () => screen.queryByTestId("chart-tooltip");
const live = () => plot().querySelector("[aria-live]")!;
const press = (key: string, more = {}) => fireEvent.keyDown(plot(), { key, ...more });

/** jsdom lays nothing out: the plot gets the size it was drawn for. */
function laidOut(width = 640, height = 220) {
  vi.spyOn(plot(), "getBoundingClientRect").mockReturnValue({ x: 0, y: 0, left: 0, top: 0, right: width, bottom: height, width, height, toJSON: () => "" });
}

describe("with the keyboard", () => {
  it("is one tab stop with a name and a sentence, and keeps the arrow keys from the player", () => {
    const { container } = render(<LineChart title="Plays per day" data={dailyTime(7)} />);
    expect(container.querySelectorAll("[tabindex]")).toHaveLength(1);
    expect(plot()).toHaveAccessibleName("Plays per day");
    expect(plot()).toHaveAccessibleDescription(/^Listening time by day/);
    expect(plot()).toHaveAttribute("aria-roledescription", "chart");
    expect(plot()).toHaveAttribute("data-arrow-nav");
    expect(fireEvent.keyDown(plot(), { key: "ArrowRight" })).toBe(false);
    expect(fireEvent.keyDown(plot(), { key: "Tab" })).toBe(true);
  });

  it("goes through the values, says each, and stops at the ends", () => {
    render(<LineChart title="Plays per day" data={dailyTime(7)} />);
    expect(live()).toHaveTextContent("");
    // Over time the latest is what people look for first.
    press("ArrowRight");
    expect(live()).toHaveTextContent("Sat, Nov 7, 2026. Listening time: ");
    expect(tooltip()).toHaveTextContent("Sat, Nov 7, 2026");
    press("ArrowLeft");
    expect(live()).toHaveTextContent("Fri, Nov 6, 2026");
    press("End");
    expect(live()).toHaveTextContent("Sat, Nov 7, 2026");
    press("ArrowRight");
    expect(live()).toHaveTextContent("Sat, Nov 7, 2026");
    press("Home");
    expect(live()).toHaveTextContent("Sun, Nov 1, 2026");
    press("Escape");
    expect(tooltip()).toBeNull();
    // It goes on where it was.
    press("ArrowRight");
    expect(live()).toHaveTextContent("Mon, Nov 2, 2026");
  });

  it("names the dates of data made by hand, which has only their keys", () => {
    const data: ChartData = { axis: "time", bucket: "day", unit: "plays", valueLabel: "Plays", pointLabel: "Day", series: [{ key: "a", label: "Plays", points: ["2026-11-01", "2026-11-02"].map((key, i) => ({ key, label: "", value: i + 3 })) }] };
    const onSelect = vi.fn();
    for (const Chart of [LineChart, BarChart, StackedBars, CalendarHeatmap]) {
      const { unmount } = render(<Chart title="Plays per day" data={data} onSelect={onSelect} />);
      press("ArrowRight");
      expect(tooltip()).toHaveTextContent(/^Mon, Nov 2, 2026/);
      press("Enter");
      expect((onSelect.mock.lastCall![0] as ChartSelection).label).toContain("Mon, Nov 2, 2026");
      unmount();
    }
    render(<RankingTable title="Best days" data={data} />);
    expect(screen.getAllByRole("rowheader").map((r) => r.textContent)).toEqual(["Sun, Nov 1, 2026", "Mon, Nov 2, 2026"]);
  });

  it("starts a calendar at the latest day that has a value", () => {
    render(<CalendarHeatmap title="2026" data={dailyTime(10, (i) => (i > 7 ? { value: null } : {}))} />);
    press("ArrowLeft");
    expect(live()).toHaveTextContent("Sun, Nov 8, 2026");
    press("ArrowLeft");
    expect(live()).toHaveTextContent("Sun, Nov 1, 2026");
  });

  it("moves between series and rows with up and down", () => {
    render(<Heatmap title="Hours" data={week()} />);
    press("ArrowRight");
    expect(live()).toHaveTextContent("Mon, 12 AM – 1 AM");
    press("ArrowDown");
    expect(live()).toHaveTextContent("Tue, 12 AM – 1 AM");
    press("End", { ctrlKey: true });
    expect(live()).toHaveTextContent("Sun, 11 PM – 12 AM");
  });

  it("opens the mark with Enter or Space, and nothing where there's nothing to open", () => {
    const open = vi.fn<(s: ChartSelection) => void>();
    const outside = vi.fn();
    const { container } = render(
      <div onKeyDown={outside}>
        <BarChart title="Plays per day" data={gappyTime()} onSelect={open} />
      </div>,
    );
    press("Home");
    expect(tooltip()).toHaveTextContent("Enter to open");
    press("Enter");
    expect(open).toHaveBeenLastCalledWith(expect.objectContaining({ label: "Sun, Nov 1, 2026", drill: { field: "day", op: "eq", value: "2026-11-01" } }));
    outside.mockClear();
    press(" ");
    expect(open).toHaveBeenCalledTimes(2);
    // Space belongs to the player everywhere else.
    expect(outside).not.toHaveBeenCalled();
    for (let i = 0; i < 8; i++) press("ArrowRight");
    expect(live()).toHaveTextContent("Mon, Nov 9, 2026. Not recorded");
    expect(tooltip()).not.toHaveTextContent("Enter to open");
    press("Enter");
    expect(open).toHaveBeenCalledTimes(2);
    expect(container.querySelector('[data-testid="chart-focus"]')).not.toBeNull();
  });
});

describe("with a pointer", () => {
  it("shows the nearest day under a mouse, opens it with a click and leaves with it", () => {
    const open = vi.fn<(s: ChartSelection) => void>();
    render(<LineChart title="Plays per day" data={dailyTime(7)} onSelect={open} />);
    laidOut();
    fireEvent.pointerMove(plot(), { clientX: 630, clientY: 4, pointerType: "mouse" });
    expect(tooltip()).toHaveTextContent("Sat, Nov 7, 2026");
    expect(tooltip()).toHaveTextContent("Click to open");
    // A mouse doesn't make a screen reader talk.
    expect(live()).toHaveTextContent("");
    fireEvent.pointerUp(plot(), { clientX: 630, clientY: 4, pointerType: "mouse", button: 0 });
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ label: "Sat, Nov 7, 2026" }));
    fireEvent.pointerLeave(plot(), { pointerType: "mouse" });
    expect(tooltip()).toBeNull();
  });

  it("shows on the first tap and opens on the second", () => {
    const open = vi.fn<(s: ChartSelection) => void>();
    render(<LineChart title="Plays per day" data={dailyTime(7)} onSelect={open} />);
    laidOut();
    const tap = (clientX: number) => {
      fireEvent.pointerMove(plot(), { clientX, clientY: 100, pointerType: "touch" });
      fireEvent.pointerUp(plot(), { clientX, clientY: 100, pointerType: "touch" });
      fireEvent.pointerLeave(plot(), { pointerType: "touch" });
    };
    tap(630);
    expect(tooltip()).toHaveTextContent("Tap again to open");
    expect(open).not.toHaveBeenCalled();
    tap(40);
    expect(tooltip()).toHaveTextContent("Sun, Nov 1, 2026");
    expect(open).not.toHaveBeenCalled();
    tap(40);
    expect(open).toHaveBeenCalledOnce();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(tooltip()).toBeNull();
  });

  it("hits the slice of a donut, the tile of a treemap, and nothing beside a point", () => {
    const { unmount } = render(<Donut title="Artists" data={artists(3)} />);
    laidOut(184, 184);
    fireEvent.pointerMove(plot(), { clientX: 165, clientY: 92, pointerType: "mouse" });
    expect(tooltip()).toHaveTextContent("Boards of Canada420 playsPlays48%Share");
    fireEvent.pointerMove(plot(), { clientX: 92, clientY: 92, pointerType: "mouse" });
    expect(tooltip()).toBeNull();
    unmount();
    const { unmount: gone } = render(<Treemap title="Artists" data={artists(3)} />);
    laidOut();
    fireEvent.pointerMove(plot(), { clientX: 10, clientY: 10, pointerType: "mouse" });
    expect(tooltip()).toHaveTextContent("Boards of Canada");
    gone();
    render(<ScatterPlot title="Tempo" data={tempo(3)} />);
    laidOut(640, 280);
    fireEvent.pointerMove(plot(), { clientX: 639, clientY: 279, pointerType: "mouse" });
    expect(tooltip()).toBeNull();
  });
});

describe("what the marks say", () => {
  it("draws gaps as gaps, estimates dotted or striped, and explains both", () => {
    const { container, rerender } = render(<LineChart title="T" data={gappyTime()} />);
    expect(container.querySelector('[data-testid="chart-gaps"]')).toHaveTextContent("Not recorded");
    // Two stretches: the line doesn't cross what wasn't recorded.
    const drawn = [...container.querySelectorAll('[data-testid="chart-line"] path')].map((p) => p.getAttribute("d")!).filter(Boolean);
    expect(drawn.length).toBeGreaterThanOrEqual(2);
    expect(within(screen.getByTestId("chart-legend")).getAllByRole("listitem").map((l) => l.textContent)).toEqual(["Estimated", "Not recorded"]);
    rerender(<BarChart title="T" data={gappyTime()} />);
    expect(container.querySelectorAll('[data-testid="chart-bar"][data-estimated]')).toHaveLength(5);
    expect(container.querySelectorAll('[data-testid="chart-bar"][data-missing]')).toHaveLength(6);
  });

  it("puts the earlier period behind, named in the legend, with the change in the tooltip", () => {
    const { container } = render(<LineChart title="T" data={comparedTime()} />);
    expect(container.querySelectorAll('[data-testid="chart-previous"]')).toHaveLength(1);
    expect(screen.getByTestId("chart-legend")).toHaveTextContent("Oct 2 – Oct 31");
    press("ArrowRight");
    expect(live().textContent).toMatch(/Oct 2 – Oct 31: .+\. (Up|Down) \d+%$/);
  });

  it("names several series in a legend, and one not at all", () => {
    const { rerender } = render(<LineChart title="T" data={genreMonths()} />);
    expect(within(screen.getByTestId("chart-legend")).getAllByRole("listitem")).toHaveLength(4);
    rerender(<LineChart title="T" data={dailyTime(5)} />);
    expect(screen.queryByTestId("chart-legend")).toBeNull();
  });

  it("adds up the series under a stack, or shows the mix", () => {
    const { rerender } = render(<StackedBars title="T" data={genreMonths()} />);
    press("ArrowRight");
    expect(tooltip()).toHaveTextContent("Together");
    rerender(<StackedBars title="T" data={genreMonths()} share />);
    expect(plot()).toHaveTextContent("100%");
    rerender(<AreaChart title="T" data={genreMonths()} />);
    press("ArrowRight");
    expect(tooltip()).toHaveTextContent("Together");
  });

  it("writes a radar's values at its spokes", () => {
    render(<RadarChart title="T" data={{ ...artists(5), unit: "share", series: [{ ...artists(5).series[0], points: artists(5).series[0].points.map((p, i) => ({ ...p, value: i === 2 ? null : 0.1 * (i + 1) })) }] }} />);
    expect(plot()).toHaveTextContent("Not recorded");
    expect(plot()).toHaveTextContent("50%");
  });

  it("keeps a fold's flow", () => {
    const all = { nodes: Array.from({ length: 12 }, (_, i) => ({ key: `0:${i}`, label: String(i), layer: 0 })).concat([{ key: "1:x", label: "x", layer: 1 }]), links: Array.from({ length: 12 }, (_, i) => ({ from: `0:${i}`, to: "1:x", value: i + 1 })) };
    const { flow, folded } = foldFlow(all, 4);
    expect(folded).toBe(8);
    expect(flow.links.reduce((n, l) => n + l.value, 0)).toBe(78);
    expect(flow.nodes.filter((n) => n.layer === 0)).toHaveLength(5);
    render(<Sankey title="T" data={flows()} />);
    press("ArrowRight");
    expect(live().textContent).toMatch(/→ .+Tracks: \d+ tracks, Share: \d+(\.\d)?%/);
  });
});

describe("as a table", () => {
  it("has every value with its unit and its reason, made when it's opened", () => {
    const { container } = render(<LineChart title="Listening" data={gappyTime()} />);
    expect(container.querySelector("table")).toBeNull();
    fireEvent.click(screen.getByText("Show as a table"));
    const rows = within(screen.getByRole("table", { name: "Listening" })).getAllByRole("row");
    expect(rows).toHaveLength(31);
    expect(rows[9]).toHaveTextContent("Mon, Nov 9, 2026Not recorded");
    expect(screen.getByRole("region", { name: "Listening, as a table" })).toHaveAttribute("tabindex", "0");
  });

  it("has all 5,000 rows, a hundred at a time", () => {
    render(<LineChart title="Listening" data={dailyTime(5000)} />);
    fireEvent.click(screen.getByText("Show as a table"));
    expect(screen.getAllByRole("row")).toHaveLength(101);
    expect(screen.getByText("100 of 5,000")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Show 100 more" }));
    expect(screen.getAllByRole("row")).toHaveLength(201);
  });
});

describe("RankingTable", () => {
  const data = { ...withPrevious(artists(12)), series: [{ ...artists(12).series[0], key: "plays", label: "Plays" }, { key: "skips", label: "Skip rate", unit: "share", points: artists(12).series[0].points.map((p, i) => ({ ...p, value: i === 3 ? null : (i * 7) % 12 / 100 })) }] };
  const rows = () => screen.getAllByTestId("ranking-row").map((r) => within(r).getByRole("rowheader").textContent!);

  it("says places and their change in words, with the arrow as decoration", () => {
    render(<RankingTable title="Top artists" data={data} />);
    const [first, , , fourth] = screen.getAllByTestId("ranking-row");
    expect(first).toHaveTextContent("1Boards of CanadaUp 2");
    expect(fourth).toHaveTextContent("New");
    expect(first.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
  });

  it("sorts by any column, with what isn't known last either way", () => {
    render(<RankingTable title="Top artists" data={data} rows={12} />);
    const header = screen.getByRole("columnheader", { name: "Skip rate" });
    fireEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(rows().at(-1)).toContain("Aphex Twin");
    fireEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "ascending");
    expect(rows()[0]).toContain("Boards of Canada");
    expect(rows().at(-1)).toContain("Aphex Twin");
    fireEvent.click(screen.getByRole("button", { name: "Artist" }));
    expect(rows()[0]).toContain("Aphex Twin");
  });

  it("leaves sorting to the server when asked", () => {
    const onSort = vi.fn();
    render(<RankingTable title="Top artists" data={data} sort={{ by: "plays", direction: "descending" }} onSort={onSort} />);
    const before = rows();
    fireEvent.click(screen.getByRole("button", { name: "Skip rate" }));
    expect(onSort).toHaveBeenCalledWith({ by: "skips", direction: "descending" });
    expect(rows()).toEqual(before);
  });

  it("links names or opens them, shows more, and gives Other no place", () => {
    const open = vi.fn<(s: ChartSelection) => void>();
    const withOther = artists(11);
    withOther.series[0].points.push({ key: "other", label: "Other", value: 900 });
    const { rerender } = render(<RankingTable title="Top" data={withOther} href={(p) => (p.key === "other" ? null : `/artists/${p.key}`)} />);
    expect(screen.getByRole("link", { name: "Burial" })).toHaveAttribute("href", "/artists/id-1");
    expect(screen.getAllByTestId("ranking-row")).toHaveLength(10);
    fireEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    expect(screen.getAllByTestId("ranking-row").at(-1)).toHaveTextContent(/^Other/);
    rerender(<RankingTable title="Top" data={withOther} onSelect={open} />);
    fireEvent.click(screen.getByRole("button", { name: "Burial" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ label: "Burial", drill: { field: "artist", op: "is", value: "id-1" } }));
    expect(screen.queryByRole("button", { name: "Other" })).toBeNull();
  });
});

describe("Progress", () => {
  it("writes the amount, the whole and the share, and opens a row", () => {
    const open = vi.fn<(s: ChartSelection) => void>();
    render(<Progress title="Metadata" data={coverage()} onSelect={open} />);
    const items = screen.getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Genre8,120 of 12,040 tracks67%");
    expect(items[3]).toHaveTextContent("Not checked yet");
    expect(items[4]).toHaveTextContent("0 of 12,040 tracks0%");
    fireEvent.click(screen.getByRole("button", { name: "Genre" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ label: "Genre", drill: 1 }));
    expect(screen.queryByRole("button", { name: "Recording code" })).toBeNull();
  });
});

describe("ResultChart", () => {
  const days = answer([["day", "time"]], [["plays", "count"], ["listening_time", "ms"]], [[["2026-11-01"], [3, 900_000]], [["2026-11-02"], [5, 1_800_000]]], { totals: { plays: { value: 8 }, listening_time: { value: 2_700_000 } } });

  it("draws an answer as the type somebody picked", () => {
    const { container, rerender } = render(<ResultChart type="line" title="Plays" result={days} options={{ metric: "plays" }} />);
    expect(container.querySelector("figure")).toHaveAttribute("data-chart", "line");
    rerender(<ResultChart type="table" title="Plays" result={days} />);
    expect(screen.getAllByRole("row")).toHaveLength(3);
    // Days aren't places.
    expect(screen.queryByRole("columnheader", { name: "#" })).toBeNull();
    rerender(<ResultChart type="stat" title="Plays" result={days} options={{ metric: "plays" }} />);
    expect(container).toHaveTextContent("8 plays");
  });

  it("says why it can't, instead of drawing something untrue", () => {
    const { container } = render(<ResultChart type="donut" title="Plays" result={days} />);
    expect(container.querySelector('[data-state="refused"]')).toHaveTextContent("A donut shows parts, not a course over time. Choose a line or bars.");
    expect(screen.getByRole("heading", { name: "Plays" })).toBeVisible();
  });

  it("loads, and shows several numbers side by side with one note", () => {
    const { container, rerender } = render(<ResultChart type="heatmap" title="Hours" result={null} state={{ kind: "loading" }} />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading Hours");
    const totals = answer([], [["plays", "count"], ["artists", "count"]], [[[], [412, 80]]], { warnings: [{ code: "day_not_over", message: "Today isn't over yet." }] });
    rerender(<ResultChart type="stat" title="Today" result={totals} />);
    expect(container).toHaveTextContent("412 plays");
    expect(container).toHaveTextContent("80 artists");
    expect(screen.getAllByText("Today isn't over yet")).toHaveLength(1);
  });

  it("doesn't draw percentages of hardly any plays, and explains an empty answer", () => {
    const little: InsightsResult = answer([["genre", "entity"]], [["skip_rate", "percent"]], [[["Jazz"], [50]]], { warnings: [{ code: "too_little_data", message: "There are fewer than 20 plays in this period, so percentages say little." }] });
    const { container, rerender } = render(<ResultChart type="bar" title="Skips" result={little} />);
    expect(container.querySelector("figure")).toHaveAttribute("data-state", "not_enough");
    const before = answer([["day", "time"]], [["plays", "count"]], [], { warnings: [{ code: "before_history", message: "The period starts before your first known play." }] });
    rerender(<ResultChart type="line" title="Plays" result={before} />);
    expect(container).toHaveTextContent("The period starts before your first known play.");
    const message = "The plays from before 2025 were summarized, so this isn’t known for them.";
    rerender(<ResultChart type="bar" title="Pauses" result={answer([["genre", "entity"]], [["pauses", "count"]], [], { warnings: [{ code: "summarized", message }] })} />);
    expect(container).toHaveTextContent(message);
  });
});
