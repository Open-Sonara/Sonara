import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComparedPeriod, Comparison } from "@/lib/timemachine/compare";
import { EvolutionPage } from "./evolution-page";

const { compare, tm, shares, nav } = vi.hoisted(() => ({
  compare: vi.fn(),
  tm: { periods: vi.fn(), resolve: vi.fn() },
  shares: { list: vi.fn() },
  nav: { search: "periods=year:2019,now&dimensions=genres,frequency", replace: vi.fn() },
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: nav.replace }),
  usePathname: () => "/time-machine/evolution",
  useSearchParams: () => new URLSearchParams(nav.search),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] }, features: {} }) }));
vi.mock("@/lib/timemachine/compare", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/compare")>();
  return { ...actual, compareApi: { compare } };
});
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});
vi.mock("@/lib/timemachine/shares", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/shares")>();
  return { ...actual, sharesApi: { ...actual.sharesApi, ...shares } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function period(spec: string, label: string, state: "sufficient" | "partial", covered: number): ComparedPeriod {
  return {
    spec,
    kind: spec.split(":")[0],
    start_day: "2019-01-01",
    end_day: "2019-12-31",
    days: 365,
    label,
    precision: "day",
    partial: false,
    partial_reasons: [],
    subject_id: null,
    coverage: { state, warnings: [], counts: { events: 100, plays: 100, listened_ms: 0, unknown_duration: 0, day_precision: 0, unmatched: 0, active_days: 50 }, covered_days: covered, days: 365, sources: [] },
    totals: { events: 100, plays: 100, listened_ms: 0, unknown_duration: 0, active_days: 50, recordings: 40, unmatched_plays: 0, hidden: 0, library_plays: 100, discoveries: 10 },
    scalars: { plays_per_day: 0.3, minutes_per_day: 1, active_share: 0.14, repeat_share: 0.2, discovery_rate: 0.1, intensity: null, artist_diversity: 0.8 },
  };
}

const comparison: Comparison = {
  id: "c1",
  cached: false,
  computed_at: "2026-12-13T10:00:00Z",
  expires_at: "2026-12-14T10:00:00Z",
  tz: "UTC",
  data_version: 1,
  algorithm_version: 1,
  periods: [period("year:2019", "2019", "partial", 120), period("now", "Now", "sufficient", 365)],
  dimensions: {
    genres: {
      dimension: "genres",
      kind: "distribution",
      basis: "measured",
      values: [
        { plays: 100, known: 90, coverage: 0.9, diversity: 0.7, values: 2 },
        { plays: 100, known: 100, coverage: 1, diversity: 0.6, values: 2 },
      ],
      items: [
        { key: "synth", label: "Synthwave", values: [{ plays: 50, share: 0.5, per_day: 0.4 }, { plays: 20, share: 0.2, per_day: 0.05 }] },
        { key: "rock", label: "Rock", values: [{ plays: 10, share: 0.1, per_day: 0.1 }, { plays: 60, share: 0.6, per_day: 0.2 }] },
      ],
      differences: [{ from: 0, to: 1, basis: "measured", rising: [{ key: "rock", change: 0.5 }], falling: [{ key: "synth", change: -0.3 }] }],
      trends: [],
    },
  },
  basis_labels: {},
  warnings: [],
};

beforeEach(() => {
  compare.mockReset();
  tm.periods.mockResolvedValue({ first_day: "2015-03-01", last_day: "2026-12-12", today: "2026-12-13", years: [2019], sources: [], pending: false, extra: {}, presets: [] });
  tm.resolve.mockImplementation(async (spec: string) => ({ items: [{ ...period(spec, spec === "now" ? "Now" : "2019", "sufficient", 365) }] }));
  shares.list.mockResolvedValue({ items: [], next_cursor: null, allow_sharing: true });
  nav.replace.mockReset();
});

describe("EvolutionPage", () => {
  it("compares the periods in the address and warns prominently about unequal coverage", async () => {
    compare.mockResolvedValue(comparison);
    wrap(<EvolutionPage />);
    const warning = await screen.findByTestId("timemachine-unequal-coverage");
    expect(compare).toHaveBeenCalledWith(["year:2019", "now"], ["frequency", "genres"]);
    expect(warning).toHaveTextContent("Unequal coverage.");
    expect(warning).toHaveTextContent("2019: partly covered, 120 of 365 days");

    const genres = screen.getByTestId("timemachine-compare-dimension-genres");
    expect(within(genres).getAllByTestId("timemachine-compare-bar").map((b) => b.getAttribute("aria-label"))).toEqual(["Synthwave: 2019 50%, Now 20%", "Rock: 2019 10%, Now 60%"]);
    expect(within(genres).getByRole("table", { name: "Genres: share of plays in each period" })).toBeInTheDocument();
    expect(within(genres).getByRole("list", { name: "Differences" })).toHaveTextContent("From 2019 to Now: more Rock (+50 points); less Synthwave (−30 points). Measured.");
    expect(within(genres).getByText("2019: known for 90% of plays.")).toBeInTheDocument();
    expect(await screen.findByTestId("timemachine-share")).toBeInTheDocument();
  });

  it("puts the chosen periods and dimensions in the address", async () => {
    nav.search = "";
    wrap(<EvolutionPage />);
    expect(screen.getAllByTestId("timemachine-compare-slot")).toHaveLength(2);
    expect(compare).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: "Genres" }));
    fireEvent.click(screen.getByTestId("timemachine-compare-run"));
    await waitFor(() => expect(nav.replace).toHaveBeenCalled());
    const url = new URL(nav.replace.mock.calls[0][0], "http://x");
    expect(url.pathname).toBe("/time-machine/evolution");
    expect(url.searchParams.get("periods")).toBe(`year:${new Date().getFullYear() - 1},now`);
    expect(url.searchParams.get("dimensions")?.split(",")).not.toContain("genres");
  });
});
