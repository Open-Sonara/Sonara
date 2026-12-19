import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dimensionColumn, HISTORY_DAYS, insightsResult, insightsStatus, insightsVocabulary, metricColumn, row } from "@/lib/insights/fixtures";
import type { InsightsQuery } from "@/lib/insights/types";
import { answer, answering } from "@/lib/insights/w1/fixtures";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { ListeningPage } from "./listening-page";

let search = "";
const { api, listening, router } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), query: vi.fn(), items: vi.fn(), filters: vi.fn(async () => ({ items: [] })) },
  listening: { overview: vi.fn(), heatmap: vi.fn(), sessions: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/listening", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w1/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w1/api")>();
  return { ...actual, listeningApi: { ...actual.listeningApi, ...listening } };
});

const NAMES: Record<string, string> = { day: "Day", week: "Week", month: "Month", outcome: "How it ended", client: "Device or app", source_kind: "Started by", context_type: "Played from", quality: "Delivered quality", network: "Network", origin: "Where it was played", track: "Track" };

/** Two rows for whatever is asked; of the devices only some are known, of "played from" nothing. */
function counted(query: InsightsQuery) {
  const key = query.dimensions![0];
  const metric = query.metrics![0];
  const time = key === "day" || key === "week";
  const known = key === "context_type" ? [] : time ? [row({ [key]: ["2026-12-07", "7 December"] }, { [metric]: 3 }), row({ [key]: ["2026-12-14", "14 December"] }, { [metric]: 5 })] : [row({ [key]: ["a", "Alpha"] }, { [metric]: 6 }, { drill: { field: key, op: "eq", value: "a" } }), row({ [key]: ["b", "Beta"] }, { [metric]: 2 }, { drill: { field: key, op: "eq", value: "b" } })];
  return insightsResult({
    columns: [dimensionColumn(key, NAMES[key] ?? key, { type: time ? "time" : "choice", grain: time ? key : null }), metricColumn(metric, "Plays")],
    rows: [...known, ...(time ? [] : [row({ [key]: [null, "Not known"] }, { [metric]: 40 })])],
    coverage: time ? [] : [{ key: "listened_ms", known: 10, total: 48, of: "starts", since: null }, { key, known: known.length ? 8 : 0, total: 48, of: "plays", since: "2026-08-22" }],
  });
}

const page = () => renderPage(<ListeningPage />);

beforeEach(() => {
  search = "";
  for (const fn of [...Object.values(api), ...Object.values(listening), ...Object.values(router)]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening" }] }));
  api.items.mockResolvedValue({ items: [], total: 0, hidden: 0, next_offset: null });
  api.query.mockImplementation(async (query: InsightsQuery) => counted(query));
  for (const [name, fn] of Object.entries(listening)) fn.mockImplementation(answering[name as keyof typeof answering] as never);
});

describe("listening", () => {
  it("shows how much over time, when, how songs ended and how they were heard", async () => {
    const { container } = page();
    expect(await screen.findByRole("heading", { name: "Listening, last 30 days" })).toBeInTheDocument();
    expect(await screen.findByTestId("insights-listening-time")).toBeInTheDocument();
    expect(await screen.findByTestId("insights-heatmap")).toHaveTextContent("Listening time: hours and weekdays");
    const how = within(screen.getByTestId("insights-ended"));
    expect(how.getByTestId("figure-completed")).toBeInTheDocument();
    expect(how.getByText("A skip says nothing about whether you like a song, only that it ended early.")).toBeInTheDocument();
    expect(await screen.findByTestId("split-client")).toHaveTextContent("Device or app");
    expect(await within(screen.getByTestId("insights-sessions")).findAllByRole("listitem")).toHaveLength(3);
    expect(within(screen.getByTestId("insights-sessions")).getByRole("link", { name: "All sessions" })).toHaveAttribute("href", "/insights/listening/sessions");
    await screen.findByTestId("insights-habits");
    await expectAccessible(container);
  });

  it("says in words what isn't known, instead of a bar that dwarfs the others", async () => {
    page();
    const devices = await screen.findByTestId("split-client");
    await within(devices).findByText(/Device or app: known for 8 of 48 plays, recorded since Aug 22, 2026/);
    expect(devices).not.toHaveTextContent("Not known");
    // about listening time, which this chart doesn't show
    expect(devices).not.toHaveTextContent("10 of 48");
    expect(await screen.findByTestId("split-context_type")).toHaveTextContent("Played from: not known for the plays of this period. Recorded since Aug 22, 2026.");
  });

  it("counts how summarized plays ended from the page's own numbers", async () => {
    api.query.mockImplementation(async (query: InsightsQuery) => ({ ...counted(query), ...(query.dimensions?.[0] === "outcome" ? { rows: [], warnings: [{ code: "summarized", message: "The older plays of this period were summarized." }] } : {}) }));
    page();
    const ended = await screen.findByTestId("split-outcome");
    const figure = (key: string) => answer("overview").figures.find((f) => f.key === key)?.value;
    await within(ended).findByText(`${figure("completed")} starts`);
    expect(ended).toHaveTextContent(`${figure("partial")} starts`);
    expect(ended).toHaveTextContent(`${figure("skips")} starts`);
    expect(ended).not.toHaveTextContent(/not known/i);
  });

  it("keeps what the charts show in the address", async () => {
    search = "period=last_30&over=plays&steps=week&heatmap=weekday&measure=plays";
    page();
    expect(await screen.findByTestId("insights-listening-time")).toHaveTextContent("Plays per week");
    expect(listening.heatmap.mock.calls.some(([kind, metric]) => kind === "weekday" && metric === "plays")).toBe(true);
    expect(screen.getByRole("combobox", { name: "Heatmap" })).toHaveTextContent("Weekdays");
    await userEvent.click(screen.getByRole("combobox", { name: "Heatmap" }));
    await userEvent.click(await screen.findByRole("option", { name: "Calendar" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights/listening?period=last_30&over=plays&steps=week&heatmap=calendar&measure=plays", { scroll: false });
  });

  it("opens the plays behind a cell's name", async () => {
    page();
    const when = await screen.findByTestId("insights-when");
    await userEvent.click(await within(when).findByRole("button", { name: "Tuesday, 8 AM – 9 AM" }));
    const sheet = await screen.findByTestId("insights-behind");
    expect(within(sheet).getByRole("heading", { name: "Tuesday, 8 AM – 9 AM" })).toBeInTheDocument();
    expect(JSON.stringify(api.items.mock.calls[0][0].filters)).toContain('{"field":"weekday","op":"eq","value":"2"},{"field":"hour","op":"eq","value":"8"}');
  });

  it("shows a long calendar a year at a time", async () => {
    search = "period=lifetime&heatmap=calendar";
    const data = answer("overview");
    Object.assign(data.period, { from: "2024-12-22", to: "2026-12-19", days: 728, label: "All time" });
    listening.overview.mockResolvedValue(data);
    page();
    const year = await screen.findByRole("combobox", { name: "Year of the calendar" });
    expect(year).toHaveTextContent("2026");
    const calendars = () => listening.heatmap.mock.calls.filter(([kind]) => kind === "calendar").map(([, , ask]) => ask.period);
    expect(calendars()).toEqual([{ from: "2026-01-01", to: "2026-12-19" }]);
    // the habits stay about the whole period
    expect(listening.heatmap.mock.calls.find(([kind]) => kind === "hour")![2].period).toEqual({ preset: "lifetime" });
    await userEvent.click(year);
    await userEvent.click(await screen.findByRole("option", { name: "2024" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights/listening?period=lifetime&heatmap=calendar&year=2024", { scroll: false });
  });

  it("offers a way on when a filter leaves nothing", async () => {
    search = `filter=${encodeURIComponent(JSON.stringify({ field: "weekday", op: "eq", value: "6" }))}`;
    const data = answer("overview");
    for (const f of data.figures) if (f.key === "starts") f.value = 0;
    listening.overview.mockResolvedValue(data);
    page();
    expect(await screen.findByText("Nothing you played in these days matches the filter.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove the filter" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights/listening", { scroll: false });
  });

  it("keeps the page when the heatmap fails", async () => {
    listening.heatmap.mockRejectedValue(refusal(500, "internal_error"));
    page();
    const when = await screen.findByTestId("insights-when");
    const again = await within(when).findByRole("button", { name: /Try again/ });
    expect(await screen.findByTestId("split-outcome")).toBeInTheDocument();
    listening.heatmap.mockImplementation(answering.heatmap as never);
    await userEvent.click(again);
    await waitFor(() => expect(within(when).queryByRole("button", { name: /Try again/ })).toBeNull());
  });
});
