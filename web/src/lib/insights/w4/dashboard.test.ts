import { describe, expect, it, vi } from "vitest";
import { dimensionColumn, insightsResult, insightsVocabulary, metricColumn, row, span } from "../fixtures";
import { addSection, addWidget, askKey, copyWidget, datasetsOf, freshId, moveSection, moveWidget, pageFields, placeOf, questionTitle, removeSection, removeWidget, resizeWidget, sameConfig, sizeOf, stepWidget, widgetsOf, widgetTitle } from "./dashboard";
import { SONGS } from "./fixtures";
import type { DashboardConfig, DashboardData, Widget, WidgetAnswer } from "./types";
import { AT_ONCE, type WidgetAsk, type WidgetCalls, fromModules, nothingKnown, widgetFetcher } from "./widget-answers";

const w = (id: string, over: Partial<Widget> = {}): Widget => ({ id, type: "bar", title: "", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["artist"] }, ...over });
const PAGE: DashboardConfig = { sections: [{ title: "", widgets: [w("a"), w("b")] }, { title: "More", widgets: [w("c")] }] };
const order = (config: DashboardConfig) => config.sections.map((s) => s.widgets.map((x) => x.id).join(""));

describe("changing a dashboard", () => {
  it("adds, copies and takes out, each with an id of its own", () => {
    expect(order(addWidget(PAGE, w("d")))).toEqual(["ab", "cd"]);
    expect(order(addWidget(PAGE, w("d"), 0))).toEqual(["abd", "c"]);
    expect(order(addWidget({ sections: [] }, w("d")))).toEqual(["d"]);
    expect(freshId({ sections: [{ title: "", widgets: [w("w1"), w("w3")] }] })).toBe("w4");
    expect(order(copyWidget(PAGE, "a"))).toEqual([`a${freshId(PAGE)}b`, "c"]);
    expect(order(removeWidget(PAGE, "c"))).toEqual(["ab", ""]);
  });
  it("moves to a place, and step by step through the sections", () => {
    expect(order(moveWidget(PAGE, "a", { section: 1, index: 5 }))).toEqual(["b", "ca"]);
    expect(order(moveWidget(PAGE, "a", { section: 0, index: 1 }))).toEqual(["ba", "c"]);
    expect(order(stepWidget(PAGE, "b", 1))).toEqual(["a", "bc"]);
    expect(order(stepWidget(PAGE, "c", -1))).toEqual(["abc", ""]);
    expect(stepWidget(PAGE, "a", -1)).toBe(PAGE);
    expect(stepWidget(PAGE, "c", 1)).toBe(PAGE);
    expect(placeOf(PAGE, "c")).toEqual({ section: 1, index: 0 });
  });
  it("keeps sizes within the grid", () => {
    const size = (change: Parameters<typeof resizeWidget>[2]) => sizeOf(widgetsOf(resizeWidget(PAGE, "a", change))[0]);
    expect(size((s) => ({ w: s.w + 9, h: s.h + 9 }))).toEqual({ w: 4, h: 3 });
    expect(size(() => ({ w: 0, h: 0 }))).toEqual({ w: 1, h: 1 });
  });
  it("keeps the widgets of a removed section", () => {
    expect(order(removeSection(PAGE, 1))).toEqual(["abc"]);
    expect(order(removeSection(PAGE, 0))).toEqual(["abc"]);
    expect(order(removeSection(addSection(PAGE, "x"), 2))).toEqual(["ab", "c"]);
    expect(order(moveSection(PAGE, 1, -1))).toEqual(["c", "ab"]);
    expect(moveSection(PAGE, 0, -1)).toBe(PAGE);
  });
  it("knows when nothing changed, and which widgets ask the same", () => {
    expect(sameConfig({ a: 1, b: null, c: [{ x: 1, y: 2 }] }, { c: [{ y: 2, x: 1 }], a: 1 })).toBe(true);
    expect(sameConfig({ a: [1, 2] }, { a: [2, 1] })).toBe(false);
    expect(askKey(w("a", { title: "x", size: { w: 4, h: 1 } }))).toBe(askKey(w("b")));
    expect(askKey(w("a", { period: { preset: "year" } }))).not.toBe(askKey(w("a")));
  });
});

describe("what things are called", () => {
  it("is the question when nobody gave a name", () => {
    expect(questionTitle({ dataset: "songs", metrics: ["tracks", "duration_ms"], dimensions: ["artist", "day"] }, [SONGS])).toBe("Tracks and Length by artist and day");
    expect(questionTitle({ dataset: "gone", metrics: ["x"] }, [SONGS])).toBe("Widget");
    expect(widgetTitle(w("a", { title: " Mine " }), {})).toBe("Mine");
    expect(widgetTitle({ id: "t", type: "text", title: "", options: { text: " \n" } }, { titles: { t: "Text" } })).toBe("Text");
    expect(widgetTitle({ id: "t", type: "text", title: "", options: { text: "\n## At a **glance**\nMore" } }, { titles: { t: "Text" } })).toBe("At a glance");
    expect(widgetTitle({ id: "t", type: "text", title: "", options: { text: "- [A list](https://example.org) of 2 * 3" } }, {})).toBe("A list of 2 * 3");
    expect([...widgetTitle({ id: "t", type: "text", title: "", options: { text: "😀".repeat(80) } }, {})]).toHaveLength(60);
    expect(widgetTitle(w("a", { query: null, preset: "p" }), { titles: { a: "Top artists" } })).toBe("Top artists");
  });
});

describe("a filter for a whole page", () => {
  it("knows every field of its data once, and where its values come from", () => {
    const vocabulary = insightsVocabulary({ datasets: [...insightsVocabulary().datasets, SONGS] });
    const fields = pageFields(["history_days", "songs", "gone"], vocabulary);
    expect(fields.fields.filter((f) => f.key === "day")).toHaveLength(1);
    expect(fields.homes.artist.key).toBe("songs");
    expect(fields.homes.weekday.key).toBe("history_days");
    expect(datasetsOf([w("a"), w("b"), { id: "t", type: "text", title: "" }, w("c", { query: null, preset: "p" })], [{ key: "p", query: { dataset: "history_days", metrics: ["plays"] } } as never])).toEqual(["songs", "history_days"]);
  });
});

describe("fetching widgets", () => {
  const answer = (id: string): WidgetAnswer => ({ id, type: "bar", title: id, state: "ready", query: null, result: null, module: null, error: null, notes: [], missing: [], reasons: [] });
  const data = (ids: string[]): DashboardData => ({ dashboard_id: "d", version: 1, period: span(), widgets: ids.map(answer), waiting: [] });
  const ask = (id: string, over: Partial<WidgetAsk> = {}): WidgetAsk => ({ dashboardId: "d", widget: w(id), frame: { period: null, compare: null, filters: null }, saved: true, now: {}, ...over });
  const calls = () => ({ data: vi.fn(async (_id: string, a: { widgets?: string[] }) => data(a.widgets ?? [])), preview: vi.fn(async (c: DashboardConfig) => data(widgetsOf(c).map((x) => x.id))) });

  it("asks together, a few at a time", async () => {
    const c = calls();
    const fetch = widgetFetcher(c as unknown as WidgetCalls);
    const ids = Array.from({ length: AT_ONCE + 2 }, (_, i) => `w${i}`);
    const found = await Promise.all(ids.map((id) => fetch(ask(id))));
    expect(found.map((f) => f.id)).toEqual(ids);
    expect(c.data.mock.calls.map(([, a]) => a.widgets?.length)).toEqual([AT_ONCE, 2]);
  });
  it("asks what isn't saved as a preview, with the page's period", async () => {
    const c = calls();
    const fetch = widgetFetcher(c as unknown as WidgetCalls);
    await Promise.all([fetch(ask("a")), fetch(ask("new", { saved: false, frame: { period: { preset: "year" }, compare: "previous", filters: null } }))]);
    expect(c.data).toHaveBeenCalledWith("d", { widgets: ["a"] });
    expect(c.preview).toHaveBeenCalledWith({ sections: [{ title: "", widgets: [w("new")] }], period: { preset: "year" }, compare: "previous" });
  });
  it("lets one broken question fail alone", async () => {
    const c = calls();
    c.preview.mockImplementation(async (config) => {
      const ids = widgetsOf(config).map((x) => x.id);
      if (ids.includes("bad")) throw new Error("no");
      return data(ids);
    });
    const fetch = widgetFetcher(c as unknown as WidgetCalls);
    const results = await Promise.allSettled(["a", "bad", "b"].map((id) => fetch(ask(id, { saved: false }))));
    expect(results.map((r) => r.status)).toEqual(["fulfilled", "rejected", "fulfilled"]);
  });
});

describe("what isn't known", () => {
  const genre = dimensionColumn("genre", "Genre");
  const rows = (...ids: (string | null)[]) => ids.map((id) => row({ genre: [id, id ?? "Not known"] }, { plays: 4 }));
  const cover = (known: number, total: number, since: string | null = null) => [{ key: "genre", known, total, of: "plays", since }];
  it("is said when nothing of it is known", () => {
    expect(nothingKnown(insightsResult({ columns: [genre, metricColumn("plays", "Plays")], rows: rows(null), coverage: cover(0, 1320) }))).toBe(`Genre isn’t known for any of the ${(1320).toLocaleString()} plays.`);
    expect(nothingKnown(insightsResult({ columns: [genre], rows: [], coverage: cover(0, 1) }))).toBe("Genre isn’t known for the 1 play.");
    expect(nothingKnown(insightsResult({ columns: [genre], rows: rows(null), coverage: [] }))).toBe("Genre isn’t known for anything here.");
  });
  it("isn't when something is, or there is nothing at all", () => {
    expect(nothingKnown(insightsResult({ columns: [genre], rows: rows("rock", null), coverage: cover(1, 3) }))).toBeNull();
    expect(nothingKnown(insightsResult({ columns: [genre], rows: rows("rock", null), coverage: [] }))).toBeNull();
    expect(nothingKnown(insightsResult({ columns: [genre], rows: [], coverage: cover(0, 0) }))).toBeNull();
    expect(nothingKnown(insightsResult({ columns: [metricColumn("plays", "Plays")], rows: [], coverage: [{ key: "plays", known: 0, total: 5, of: "plays", since: null }] }))).toBeNull();
  });

  it("says whose a number is, and when only the groups are a module's", () => {
    const of = <T extends object>(column: T, external: string) => ({ ...column, external });
    const plays = metricColumn("plays", "Plays"), steps = of(metricColumn("steps", "Steps"), "Walks"), tempo = of(dimensionColumn("tempo", "Tempo"), "Walks"), key = of(dimensionColumn("key", "Key"), "Keys");
    expect(fromModules(insightsResult({ columns: [dimensionColumn("genre", "Genre"), plays], rows: [] }))).toEqual([]);
    expect(fromModules(insightsResult({ columns: [tempo, plays], rows: [] }))).toEqual([{ name: "Walks", labels: true }]);
    expect(fromModules(insightsResult({ columns: [tempo, key, plays, steps], rows: [] }))).toEqual([{ name: "Walks", labels: false }, { name: "Keys", labels: true }]);
  });
});
