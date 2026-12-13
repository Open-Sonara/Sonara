import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { Overview } from "@/lib/timemachine/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { TimeMachineOverview } from "../overview";
import { tmItem, tmReference } from "../shared/test-fixtures";

const { tm, mixes, push } = vi.hoisted(() => ({ tm: { overview: vi.fn() }, mixes: { generate: vi.fn() }, push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/time-machine" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: vi.fn(() => true) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});
vi.mock("@/lib/timemachine/mixes", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/mixes")>();
  return { ...actual, mixesApi: { ...actual.mixesApi, ...mixes } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>,
  );
}

const view = (blocks: Overview["blocks"]): Overview => ({ today: "2026-12-13", tz: "UTC", data_version: 1, status: "ready", pinned: true, blocks });

beforeEach(() => {
  for (const fn of [tm.overview, mixes.generate, push]) fn.mockReset();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("W1 overview panels", () => {
  it("shows On This Day in short with recordings played then, playable first", async () => {
    tm.overview.mockResolvedValue(
      view([
        { name: "on_this_day", data: { day: "2026-12-13", window: 3, years: [2019, 2023], nearby_years: [2021], plays: 12, nearby_plays: 4, recordings: 7, featured: [tmItem(0, { evidence: { kinds: ["played"], plays: 5 } }), tmReference(1)] } },
      ]),
    );
    wrap(<TimeMachineOverview />);
    const panel = await screen.findByTestId("timemachine-on-this-day");
    expect(within(panel).getByTestId("timemachine-on-this-day-summary")).toHaveTextContent("On 13 December in 2023 and 2019: 12 plays of 7 recordings.");
    expect(panel).toHaveTextContent("Within 3 days of it: 4 plays in 2021.");
    expect(within(panel).getByText("Played 5 times on this date in earlier years")).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: "See every year" })).toHaveAttribute("href", "/time-machine/on-this-day");
    expect(screen.getByTestId("timemachine-today")).toHaveTextContent("Today is");
  });

  it("makes a suggested soundtrack only when chosen, and opens it", async () => {
    const config = { name: "The sound of 2019: 2019", strategy: "representative" as const, periods: ["year:2019"], max_tracks: 50 };
    tm.overview.mockResolvedValue(
      view([
        {
          name: "suggested_soundtracks",
          data: { items: [{ key: "year:2019", name: "The sound of 2019", description: "A sample of what you played in 2019.", plays: 420, period: { spec: "year:2019", label: "2019" }, config }] },
        },
      ]),
    );
    mixes.generate.mockResolvedValue({ mix: { id: "m1" }, snapshot: null });
    const user = userEvent.setup();
    wrap(<TimeMachineOverview />);
    const panel = await screen.findByTestId("timemachine-suggested-soundtracks");
    expect(panel).toHaveTextContent("2019 · 420 plays");
    expect(mixes.generate).not.toHaveBeenCalled();
    await user.click(within(panel).getByTestId("timemachine-suggestion-make"));
    await waitFor(() => expect(mixes.generate).toHaveBeenCalledWith(config));
    expect(push).toHaveBeenCalledWith("/time-machine/soundtracks/m1");
  });

  it("links each year to the Timeline", async () => {
    tm.overview.mockResolvedValue(view([{ name: "periods", data: { first_day: "2019-04-02", last_day: "2026-12-10", pending: false, years: [{ year: 2026, spec: "year:2026", plays: 60 }, { year: 2019, spec: "year:2019", plays: 40 }], presets: [] } }]));
    wrap(<TimeMachineOverview />);
    const panel = await screen.findByTestId("timemachine-years");
    const links = within(panel).getAllByRole("link").filter((l) => l.getAttribute("href")?.includes("view=year"));
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/time-machine/timeline?view=year&at=2019", "/time-machine/timeline?view=year&at=2026"]);
    expect(links[1]).toHaveTextContent("2026 · 60 plays");
  });
});
