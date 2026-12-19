import { beforeEach, describe, expect, it, vi } from "vitest";
import ANSWERS from "../chart/engine-answers.json";
import type { InsightsResult } from "../types";
import { bestType, type Building, buildingOf, changeQuestion, datasetGroups, orderOf, orders, queryOf, startQuestion, typesFor, widgetOf } from "./building";
import { draftChanged, useDrafts } from "./drafts";
import { SONGS } from "./fixtures";
import { widgetProblems } from "./problems";
import { refusal } from "./testing";
import type { DashboardConfig, DashboardData, Widget, WidgetAnswer, WidgetPreset } from "./types";
import { AT_ONCE, type WidgetAsk, type WidgetCalls, widgetFetcher } from "./widget-answers";
import { ApiError } from "@/lib/api/errors";

const answer = (name: keyof typeof ANSWERS) => ANSWERS[name] as unknown as InsightsResult;
const PRESET: WidgetPreset = { key: "top", title: "Top songs", description: "", type: "bar", group: "g", group_label: "G", query: { dataset: "songs", metrics: ["tracks", "duration_ms"], dimensions: ["artist"], limit: 10 }, size: { w: 2, h: 2 }, options: {} };
const building = (over: Partial<Building> = {}): Building => ({ ...buildingOf(undefined), ...over });

describe("a question", () => {
  it("starts with a dataset's first number and takes a list of ten when it's split by things", () => {
    const start = startQuestion(SONGS);
    expect(queryOf(start)).toEqual({ dataset: "songs", metrics: ["tracks"] });
    const byArtist = changeQuestion(start, { dimensions: ["artist"] }, SONGS);
    expect(queryOf(byArtist)).toEqual({ dataset: "songs", metrics: ["tracks"], dimensions: ["artist"], limit: 10 });
    expect(queryOf(changeQuestion(byArtist, { dimensions: ["month"] }, SONGS))).toEqual({ dataset: "songs", metrics: ["tracks"], dimensions: ["month"] });
  });

  it("forgets an order by what is gone, and what only a split has", () => {
    const q = { ...startQuestion(SONGS), metrics: ["tracks", "score"], dimensions: ["artist"], limit: 10, other: true, sort: orderOf("score:asc") };
    expect(q.sort).toEqual({ by: "score", direction: "asc" });
    expect(changeQuestion(q, { metrics: ["tracks"] }, SONGS).sort).toBeNull();
    expect(changeQuestion(q, { dimensions: [] }, SONGS)).toMatchObject({ limit: null, other: false, sort: null });
    expect(changeQuestion(q, { limit: null }, SONGS)).toMatchObject({ limit: null, other: false });
  });

  it("names its orders by what they sort", () => {
    const q = { ...startQuestion(SONGS), dimensions: ["artist"] };
    expect(orders(q, SONGS).map((o) => o.label)).toEqual(["As usual: the most first", "Tracks, highest first", "Tracks, lowest first", "Artist, A to Z", "Artist, Z to A"]);
    expect(orders({ ...q, dimensions: ["month"] }, SONGS)[0].label).toBe("As usual: dates in order");
    expect(orderOf("")).toBeNull();
  });

  it("puts datasets about the person first", () => {
    expect(datasetGroups([SONGS, { ...SONGS, key: "mine", scope: "personal" }]).map((g) => g.label)).toEqual(["Yours", "The library"]);
  });
});

describe("ways to draw an answer", () => {
  it("says which fit, and why the others don't", () => {
    const one = typesFor(answer("number"), null);
    expect(one.find((t) => t.type === "stat")).toMatchObject({ ok: true, reason: null });
    const line = one.find((t) => t.type === "line");
    expect(line?.ok).toBe(false);
    expect(line?.reason).toBeTruthy();
  });
  it.each([
    ["number", "stat"],
    ["days", "line"],
    ["ranking", "bar"],
  ] as const)("draws %s as %s by itself", (name, type) => {
    const result = answer(name);
    expect(bestType(result, typesFor(result, null))).toBe(type);
  });
});

describe("the stored widget", () => {
  it("is nothing while something is missing", () => {
    expect(widgetOf(building(), "bar", [PRESET])).toBeNull();
    expect(widgetOf(building({ source: "text", text: "  " }), "bar", [])).toBeNull();
    expect(widgetOf(building({ source: "module" }), "bar", [])).toBeNull();
  });
  it("keeps a ready-made one's size until it's drawn another way, and only the number that is drawn", () => {
    const b = building({ preset: "top", metric: "duration_ms", note: " Mine " });
    expect(widgetOf(b, "bar", [PRESET])).toEqual({ id: "new", title: "", type: "bar", preset: "top", size: { w: 2, h: 2 }, options: { note: "Mine" } });
    expect(widgetOf(b, "donut", [PRESET])).toMatchObject({ size: { w: 2, h: 1 }, options: { metric: "duration_ms", note: "Mine" } });
    expect(widgetOf(b, "stat", [PRESET])).toMatchObject({ size: { w: 1, h: 1 } });
  });
  it("comes back as it was", () => {
    const widget: Widget = { id: "w1", type: "line", title: "By month", query: { dataset: "songs", metrics: ["tracks"], dimensions: ["month"] }, period: { preset: "year" }, compare: "none", size: { w: 4, h: 2 }, options: { note: "n" } };
    expect(widgetOf(buildingOf(widget), "line", [])).toEqual({ ...widget, id: "new" });
    const text: Widget = { id: "t", type: "text", title: "", size: { w: 2, h: 1 }, options: { text: "# Hi" } };
    expect(widgetOf(buildingOf(text), "table", [])).toEqual({ ...text, id: "new" });
  });
});

describe("what the server didn't accept", () => {
  const widgets: Widget[] = [{ id: "a", type: "stat", title: "" }, { id: "b", type: "bar", title: "" }];
  const error = (fields: Record<string, string[]>) => new ApiError({ status: 422, code: "validation_error", message: "No.", details: { fields } });
  it("is said at the widget it's about", () => {
    const found = widgetProblems(error({ "config.sections[1].widgets[0].query.metrics": ["are too many"], "config.period": ["is too long"] }), { sections: [{ title: "", widgets: [] }, { title: "", widgets }] });
    expect([...found.at.keys()]).toEqual(["a"]);
    expect(found.rest).toHaveLength(1);
  });
  it("also in a report, and nothing of another kind of failure", () => {
    expect([...widgetProblems(error({ "config.widgets[1].type": ["doesn’t fit"] }), { widgets }).at.keys()]).toEqual(["b"]);
    expect(widgetProblems(new Error("offline"), { widgets })).toEqual({ at: new Map(), rest: [] });
  });
});

describe("a draft", () => {
  const CONFIG: DashboardConfig = { sections: [{ title: "", widgets: [] }] };
  const other = (title: string): DashboardConfig => ({ sections: [{ title, widgets: [] }] });
  beforeEach(() => useDrafts.setState({ drafts: {} }));
  const draft = () => useDrafts.getState().drafts.d;
  it("stays when editing begins again, undoes step by step and keeps the changes over a newer version", () => {
    const { begin, change, undo, rebase, drop } = useDrafts.getState();
    begin({ id: "d", version: 3, config: CONFIG });
    expect(draftChanged(draft())).toBe(false);
    change("d", () => other("One"));
    change("d", (c) => ({ ...c })); // the same again is no step
    change("d", () => other("Two"));
    begin({ id: "d", version: 4, config: CONFIG });
    expect(draft()).toMatchObject({ version: 3, config: other("Two") });
    expect(draft().past).toHaveLength(2);
    undo("d");
    expect(draft().config).toEqual(other("One"));
    rebase({ id: "d", version: 5, config: other("Theirs") });
    expect(draft()).toMatchObject({ version: 5, config: other("One") });
    expect(draftChanged(draft())).toBe(true);
    drop("d");
    expect(draft()).toBeUndefined();
  });
});

describe("asking for widgets", () => {
  const FRAME = { period: null, compare: null, filters: null };
  const ask = (id: string, over: Partial<WidgetAsk> = {}): WidgetAsk => ({ dashboardId: "d1", widget: { id, type: "stat", title: "" }, frame: FRAME, saved: true, now: {}, ...over });
  const answers = (ids: readonly string[]): DashboardData => ({ dashboard_id: "d1", version: 1, period: answer("number").period, waiting: [], widgets: ids.map((id) => ({ id, type: "stat", title: id, state: "ready", query: null, result: null, module: null, error: null, notes: [], missing: [], reasons: [] }) satisfies WidgetAnswer) });
  const calls = () => ({ data: vi.fn<WidgetCalls["data"]>(async (_, { widgets }) => answers(widgets ?? [])), preview: vi.fn<WidgetCalls["preview"]>(async (config) => answers(config.sections[0].widgets.map((w) => w.id))) });

  it("puts what is asked in one moment together, a few at a time", async () => {
    const c = calls();
    const fetch = widgetFetcher(c);
    const ids = Array.from({ length: AT_ONCE + 2 }, (_, i) => `w${i}`);
    const found = await Promise.all(ids.map((id) => fetch(ask(id))));
    expect(found.map((f) => f.id)).toEqual(ids);
    expect(c.data.mock.calls.map(([, a]) => a.widgets?.length)).toEqual([AT_ONCE, 2]);
    expect(c.preview).not.toHaveBeenCalled();
  });
  it("asks for what isn't saved with its whole question, and alone when one of them can't be read", async () => {
    const c = calls();
    c.preview.mockImplementation(async (config) => {
      const ids = config.sections[0].widgets.map((w) => w.id);
      if (ids.includes("bad")) throw refusal(422, "validation_error");
      return answers(ids);
    });
    const fetch = widgetFetcher(c);
    const period = { preset: "last_7" as const };
    const [good, bad] = await Promise.allSettled([fetch(ask("good", { saved: false, frame: { ...FRAME, period } })), fetch(ask("bad", { saved: false, frame: { ...FRAME, period } }))]);
    expect(good.status).toBe("fulfilled");
    expect(bad.status).toBe("rejected");
    expect(c.preview).toHaveBeenCalledTimes(3);
    expect(c.preview.mock.calls[0][0]).toMatchObject({ period });
  });
  it("says when a widget isn't there any more", async () => {
    const c = calls();
    c.data.mockResolvedValue(answers([]));
    await expect(widgetFetcher(c)(ask("gone"))).rejects.toThrow("isn’t on the saved dashboard");
  });
});
