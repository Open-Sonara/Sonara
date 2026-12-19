import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HISTORY_DAYS, insightsStatus, insightsVocabulary } from "@/lib/insights/fixtures";
import type { CompareRequest, InsightsComparison, InsightsResult } from "@/lib/insights/types";
import { answer } from "@/lib/insights/w1/fixtures";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { ComparePage } from "./compare-page";

let search = "";
const { api, router } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), query: vi.fn(), items: vi.fn(), filters: vi.fn(), compare: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/compare", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }) }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});

/** What the server has for the sections that were asked for; the first request has the numbers, the second the rest. */
function asked(from: InsightsComparison, request: CompareRequest): InsightsComparison {
  return { ...from, sections: from.sections.filter((s) => !request.sections || request.sections.includes(s.key)) };
}
const serve = (from: () => InsightsComparison) => api.compare.mockImplementation(async (request: CompareRequest) => asked(from(), request));
const isFirst = (request: CompareRequest) => request.sections!.includes("listening");
const page = () => renderPage(<ComparePage />);
const address = () => decodeURIComponent(String(router.replace.mock.lastCall?.[0]));

beforeEach(() => {
  search = "period=month";
  for (const fn of [...Object.values(api), ...Object.values(router)]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening" }] }));
  api.items.mockResolvedValue({ items: [], total: 0, hidden: 0, next_offset: null });
  api.query.mockRejectedValue(refusal(422, "invalid"));
  serve(() => answer("compare"));
});

describe("comparing two periods", () => {
  it("leads with a sentence, then the numbers with their change as an amount and as a percentage", async () => {
    const { container } = page();
    expect(await screen.findByTestId("compare-lead")).toHaveTextContent("This month: 6 h 10 min of listening. That is 2 h 42 min more than November 2026 (+78%).");
    expect(screen.getByTestId("compare-rests")).toHaveTextContent("This month isn’t over, so of every period only the first 19 days are counted. Only you can see this.");
    const numbers = within(screen.getByTestId("compare-numbers"));
    expect(numbers.getByRole("columnheader", { name: /November 2026/ })).toHaveTextContent("1 to 19 November 2026");
    const change = within(numbers.getByRole("row", { name: /Listening time/ })).getAllByRole("cell").at(-1)!;
    expect(within(change).getByText("+2 h 42 min")).toBeInTheDocument();
    expect(within(change).getByText("+78%")).toBeInTheDocument();
    expect(await screen.findByTestId("compare-top-artist")).toBeInTheDocument();
    await expectAccessible(container);
  });

  it("asks for what the address says, with the numbers first", async () => {
    search = "period=year&with=year:2025,year:2024";
    page();
    await waitFor(() => expect(api.compare).toHaveBeenCalledTimes(2));
    const [first, second] = api.compare.mock.calls.map(([request]) => request as CompareRequest);
    expect(first).toEqual({ period: { preset: "year" }, to: { spec: "year:2025" }, more: [{ spec: "year:2024" }], sections: ["listening", "sessions", "tracks"] });
    expect(second.sections).toEqual(["artists", "albums", "genres", "versions", "sound", "library"]);
  });

  it("shows who is new, back or gone, whose songs can become a playlist", async () => {
    page();
    const changes = within(await screen.findByTestId("compare-changes"));
    expect(changes.getByText("11 artists were played in both.")).toBeInTheDocument();
    expect(within(changes.getByRole("region", { name: "New" })).getByText("None")).toBeInTheDocument();
    const gone = within(changes.getByRole("region", { name: "Not played any more" }));
    expect(gone.getAllByRole("listitem")[0]).toHaveTextContent("Mirza2 plays");
    expect(gone.getByRole("button", { name: /Playlist of their songs/ })).toBeInTheDocument();
  });

  it("has the first five of a list, all of them on paper and when asked for", async () => {
    serve(() => {
      const data = answer("compare");
      const { top } = data.sections.find((s) => s.key === "artists")!.data as { top: InsightsResult };
      top.rows = Array.from({ length: 7 }, (_, i) => ({ ...top.rows[0], keys: { artist: { ...top.rows[0].keys.artist!, id: `artist-${i}`, label: `Artist ${i}` } } }));
      return data;
    });
    page();
    const table = await screen.findByTestId("compare-top-artist");
    const rows = within(table).getAllByRole("rowheader");
    expect(rows).toHaveLength(7);
    expect(rows[5].closest("tr")).toHaveClass("hidden", "print:table-row");
    const all = within(screen.getByTestId("compare-artists")).getByRole("button", { name: "Show all 7 artists" });
    await userEvent.click(all);
    expect(rows[5].closest("tr")).not.toHaveClass("hidden");
    expect(within(screen.getByTestId("compare-artists")).getByRole("button", { name: "Show 5 artists" })).toHaveAttribute("aria-expanded", "true");
  });

  it("opens what is behind a number, for the period of its column", async () => {
    page();
    await userEvent.click(await screen.findByRole("button", { name: /^Skips, November 2026: 10\./ }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Skips");
    await waitFor(() => expect(api.items).toHaveBeenCalled());
    expect(JSON.stringify(api.items.mock.calls[0][0])).toContain('"from":"2026-11-01","to":"2026-11-19"');
    expect(JSON.stringify(api.items.mock.calls[0][0])).toContain("skipped");
  });

  it("prints itself and saves itself as a file", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    page();
    await userEvent.click(await screen.findByTestId("compare-print"));
    expect(print).toHaveBeenCalledOnce();
    expect(screen.getByTestId("insights-compare")).toHaveAttribute("data-print-root");
    expect(screen.getByTestId("compare-periods")).toHaveClass("print:hidden");
    print.mockRestore();
  });
});

describe("choosing the periods", () => {
  it("has the usual pairs, and shows which one is open", async () => {
    page();
    expect(await screen.findByRole("button", { name: "This month with last month" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "The last 30 days with the 30 before" }));
    expect(address()).toBe("/insights/compare?period=last_30&with=previous");
  });

  it("names the period before when another one is chosen or added", async () => {
    page();
    await screen.findByTestId("compare-lead");
    await userEvent.click(screen.getByRole("button", { name: "Add a period" }));
    expect(address()).toBe("/insights/compare?period=month&with=previous,month:2026-10");
    await userEvent.click(screen.getByRole("combobox", { name: "Compared with" }));
    await userEvent.click(await screen.findByRole("option", { name: "Another period" }));
    expect(address()).toBe("/insights/compare?period=month&with=month:2026-11");
  });

  it("takes periods out again and stops at four", async () => {
    search = "period=year:2026&with=year:2025,year:2024,year:2023";
    serve(() => answer("compare_three"));
    page();
    expect(screen.queryByRole("button", { name: "Add a period" })).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Take out the third period" }));
    expect(address()).toBe("/insights/compare?period=year:2026&with=year:2025,year:2023");
  });

  it("asks for another period beside all time, which has none before it", async () => {
    search = "period=lifetime";
    page();
    expect(await screen.findByText("All time has nothing before it")).toBeInTheDocument();
    expect(api.compare).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("combobox", { name: "Compared with" }));
    expect(screen.queryByRole("option", { name: "The period before" })).not.toBeInTheDocument();
    expect(await screen.findByRole("option", { name: "Another period" })).toBeInTheDocument();
  });
});

describe("more than two periods", () => {
  it("has the change under each number, and lets the lists be about another one", async () => {
    search = "period=year:2026&with=year:2025,year:2024";
    serve(() => answer("compare_three"));
    const { container } = page();
    const numbers = within(await screen.findByTestId("compare-numbers"));
    expect(numbers.queryByRole("columnheader", { name: "Change" })).not.toBeInTheDocument();
    expect(numbers.getAllByRole("columnheader").map((h) => h.firstChild?.textContent)).toEqual(["Number", "2026", "2025", "2024"]);
    const cells = within(numbers.getByRole("row", { name: /^Plays/ })).getAllByRole("cell");
    expect(cells[1]).toHaveTextContent("1,347");
    expect(within(cells[1]).getByText("−6")).toBeInTheDocument();
    const changes = within(await screen.findByTestId("compare-changes"));
    expect(changes.getByRole("heading", { name: "2026 and 2025" })).toBeInTheDocument();
    await userEvent.click(changes.getByRole("combobox", { name: "Artists: compare 2026 with" }));
    await userEvent.click(await screen.findByRole("option", { name: "With 2024" }));
    expect(changes.getByRole("heading", { name: "2026 and 2024" })).toBeInTheDocument();
    await expectAccessible(container);
  });
});

describe("where there isn't enough", () => {
  it("says so in place of percentages and parts", async () => {
    serve(() => {
      const few = answer("compare");
      const listening = few.sections.find((s) => s.key === "listening")!.data as InsightsResult;
      listening.comparison!.enough_data = false;
      for (const value of Object.values(listening.totals!)) value!.percent = null;
      const shifts = (key: string) => (few.sections.find((s) => s.key === key)!.data as { shifts: { part_of: unknown; items: unknown[] } }).shifts;
      shifts("genres").items = [];
      // enough plays, but only three of them say which version it was
      Object.assign(shifts("versions"), { part_of: { value: 3, previous: 3 }, items: [{ id: "live", label: "Live performance", value: 66.7, previous: 100, change: -33.3, plays: 2, previous_plays: 3 }] });
      return few;
    });
    page();
    expect(await screen.findByText(/There are no percentages where a period has fewer than 20 plays/)).toBeInTheDocument();
    expect(within(screen.getByRole("row", { name: /Listening time/ })).queryByText(/%/)).not.toBeInTheDocument();
    expect(await screen.findByTestId("compare-genres")).toHaveTextContent("Too few plays to compare parts of them: each period needs 20 with a known genre.");
    expect(screen.getByTestId("compare-versions")).toHaveTextContent("Too few plays to compare parts of them: each period needs 20 with a known kind of version.");
  });

  it("doesn't call a period before the history empty", async () => {
    serve(() => {
      const before = answer("compare");
      const listening = before.sections.find((s) => s.key === "listening")!.data as InsightsResult;
      for (const value of Object.values(listening.totals!)) Object.assign(value!, { previous: null, percent: null, change: null });
      return before;
    });
    page();
    expect(await screen.findByTestId("compare-lead")).toHaveTextContent("Nothing is known of November 2026.");
    expect(within(within(screen.getByTestId("compare-numbers")).getByRole("row", { name: /^Plays/ })).getByText("Not known")).toBeInTheDocument();
    expect(await screen.findByTestId("compare-changes")).toHaveTextContent("Nothing is known of November 2026, so which artists are new, back or gone can’t be told.");
  });

  it("says when nothing was played in either", async () => {
    serve(() => {
      const none = answer("compare");
      const listening = none.sections.find((s) => s.key === "listening")!.data as InsightsResult;
      for (const value of Object.values(listening.totals!)) Object.assign(value!, { value: 0, previous: 0, percent: null });
      return none;
    });
    page();
    expect(await screen.findByText("No listening in these periods")).toBeInTheDocument();
  });

  it("leads somewhere when there is no history at all", async () => {
    api.status.mockResolvedValue(insightsStatus({ history: { first_day: null, last_day: null, plays: 0 } as never }));
    page();
    await waitFor(() => expect(screen.queryByTestId("insights-compare")).not.toBeInTheDocument());
    expect(screen.queryByTestId("compare-lead")).not.toBeInTheDocument();
  });

  it("shows the numbers when the rest fails, and one failed section beside the others", async () => {
    api.compare.mockImplementation(async (request: CompareRequest) => {
      if (!isFirst(request)) throw refusal(422, "invalid");
      return asked(answer("compare"), request);
    });
    page();
    expect(await screen.findByTestId("compare-numbers")).toBeInTheDocument();
    const failed = (await screen.findByText("Couldn’t load artists, tracks and genres")).closest<HTMLElement>("[role=alert]")!;
    serve(() => {
      const data = answer("compare");
      Object.assign(data.sections.find((s) => s.key === "artists")!, { status: "too_heavy", data: null, message: null });
      return data;
    });
    await userEvent.click(within(failed).getByRole("button", { name: /Try again/ }));
    expect(await screen.findByTestId("compare-artists")).toHaveTextContent("This takes too long to count while you wait. Choose shorter periods.");
    expect(screen.getByTestId("compare-top-track")).toBeInTheDocument();
  });
});
