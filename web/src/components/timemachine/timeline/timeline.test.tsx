import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PeriodStatistics, Timeline, TimelineBucket } from "@/lib/timemachine/types";
import { TimelinePage } from "./timeline-page";

let search = new URLSearchParams();
const { router, tm } = vi.hoisted(() => ({
  router: { push: vi.fn(), replace: vi.fn() },
  tm: { periods: vi.fn(), preferences: vi.fn(), timeline: vi.fn(), statistics: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/time-machine/timeline", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const b = (start: string, plays: number, over: Partial<TimelineBucket> = {}): TimelineBucket => ({ start, end: start, label: start, plays, events: plays, listened_ms: plays * 180_000, unknown_duration: 0, state: "activity", silent_sources: [], ...over });
const timeline = (buckets: TimelineBucket[]): Timeline => ({ zoom: "month", start: "2026-01-01", end: "2026-12-31", tz: "UTC", data_version: 1, buckets, markers: [], warnings: [] });
const stats: PeriodStatistics = {
  period: { spec: "day:2026-01-01", kind: "day", start_day: "2026-01-01", end_day: "2026-01-01", days: 1, label: "1 January 2026", precision: "day", partial: false, partial_reasons: [], subject_id: null },
  coverage: { state: "sufficient", warnings: [], counts: { events: 5, plays: 5, listened_ms: 900_000, unknown_duration: 0, day_precision: 0, unmatched: 0, active_days: 1 }, covered_days: 1, days: 1, sources: [] },
  totals: { events: 5, plays: 5, listened_ms: 900_000, unknown_duration: 0, day_precision: 0, unmatched: 0, active_days: 1, recordings: 3, artists: 1, albums: 1, unmatched_plays: 0 },
  top: { recordings: [], artists: [{ id: "a1", name: "Band", plays: 5, listened_ms: 900_000, recordings: 3, share: 1 }], albums: [], genres: [], genre_diversity: null },
  discoveries: 2,
  busiest_day: null,
  hidden: 0,
  warnings: [],
};

beforeEach(() => {
  search = new URLSearchParams("view=year&at=2026");
  for (const fn of [...Object.values(tm), ...Object.values(router)]) fn.mockReset();
  tm.periods.mockResolvedValue({ first_day: "2025-03-01", last_day: "2026-12-12", today: "2026-12-13", years: [], sources: [], pending: false, extra: {}, presets: [] });
  tm.preferences.mockResolvedValue({ week_starts: "monday" });
  tm.timeline.mockResolvedValue(timeline([b("2026-01-01", 5), b("2026-01-02", 0, { state: "silent", silent_sources: ["Last.fm"] }), b("2026-01-03", 0, { state: "no_data" })]));
  tm.statistics.mockResolvedValue(stats);
});

describe("Timeline", () => {
  it("reads a year as days and says every cell's state in words", async () => {
    wrap(<TimelinePage />);
    const grid = await screen.findByRole("grid", { name: "Listening, 2026" });
    expect(tm.timeline).toHaveBeenCalledWith({ zoom: "month", start: "2026-01-01", end: "2026-12-31", markers: ["eras", "chapters", "milestones", "memories", "playlists_created", "playlist_revisions"] });
    const cells = within(grid).getAllByRole("gridcell").filter((c) => c.hasAttribute("data-cell"));
    expect(cells.map((c) => c.textContent)).toEqual([
      "1 January 2026: 5 plays, 15 min.1",
      "2 January 2026: No plays recorded by Last.fm.2",
      "3 January 2026: No source of your listening history covers this time.3",
    ]);
    expect(cells.filter((c) => c.tabIndex === 0)).toHaveLength(1);
    expect(grid).toHaveAttribute("data-arrow-nav");
    expect(screen.getByTestId("timeline-legend")).toHaveTextContent("No data");
    expect(screen.getByTestId("timeline-legend")).toHaveTextContent("No plays recorded");
    // the table scrolls, so it can be focused (to scroll it with the keyboard) and is named
    const table = screen.getByRole("region", { name: "Listening, 2026, as a table" });
    expect(table).toHaveAttribute("tabindex", "0");
    expect(within(table).getByTestId("timeline-table")).toBeInTheDocument();
  });

  it("moves with the arrow keys, selects with Enter and zooms in with Enter again", async () => {
    wrap(<TimelinePage />);
    const grid = await screen.findByRole("grid");
    const first = within(grid).getAllByRole("gridcell").find((c) => c.dataset.cell === "day:2026-01-01")!;
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowRight" });
    await waitFor(() => expect((document.activeElement as HTMLElement).dataset.cell).toBe("day:2026-01-02"));
    fireEvent.keyDown(document.activeElement!, { key: "Enter" });
    expect(router.replace).toHaveBeenCalledWith("/time-machine/timeline?view=year&at=2026&period=day%3A2026-01-02", { scroll: false });
  });

  it("shows the selected period's statistics and zooms into it", async () => {
    search = new URLSearchParams("view=year&at=2026&period=day:2026-01-01");
    const user = userEvent.setup();
    wrap(<TimelinePage />);
    const panel = await screen.findByTestId("timeline-stats");
    await within(panel).findByTestId("timeline-stats-totals");
    expect(tm.statistics).toHaveBeenCalledWith("day:2026-01-01", 10);
    expect(within(panel).getByRole("link", { name: "Band" })).toHaveAttribute("href", "/artists/a1");
    expect(within(panel).getByTestId("timeline-link-soundtrack")).toHaveAttribute("href", "/time-machine/soundtracks/new?period=day%3A2026-01-01");
    expect(within(panel).getByTestId("timeline-link-otd")).toHaveAttribute("href", "/time-machine/on-this-day?date=2026-01-01");
    await user.click(within(panel).getByTestId("timeline-zoom-in"));
    expect(router.push).toHaveBeenCalledWith("/time-machine/timeline?view=day&at=2026-01-01", { scroll: false });
    const selected = within(screen.getByRole("grid")).getAllByRole("gridcell").find((c) => c.getAttribute("aria-selected") === "true")!;
    fireEvent.keyDown(selected, { key: "Enter" });
    expect(router.push).toHaveBeenCalledTimes(2);
  });

  it("turns markers off, down to none", async () => {
    const user = userEvent.setup();
    wrap(<TimelinePage />);
    await screen.findByRole("grid");
    const toggles = screen.getByTestId("timeline-markers");
    for (const box of within(toggles).getAllByRole("checkbox")) await user.click(box);
    await waitFor(() => expect(tm.timeline).toHaveBeenLastCalledWith(expect.objectContaining({ markers: ["none"] })));
    expect(within(toggles).queryByText("Recovery points")).toBeNull(); // needs vault.use
  });

  it("says there's nothing to look back on without history", async () => {
    tm.periods.mockResolvedValue({ first_day: null, last_day: null, today: "2026-12-13", years: [], sources: [], pending: false, extra: {}, presets: [] });
    wrap(<TimelinePage />);
    expect(await screen.findByText("Nothing to look back on yet")).toBeInTheDocument();
    expect(tm.timeline).not.toHaveBeenCalled();
  });
});
