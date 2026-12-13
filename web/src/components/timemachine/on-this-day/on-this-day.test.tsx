import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { OnThisDay, OnThisDayYear } from "@/lib/timemachine/on-this-day";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { tmItem, tmReference } from "../shared/test-fixtures";
import { OnThisDayPage } from "./on-this-day-page";

let search = new URLSearchParams();
const permissions = ["library.stream", "playlists.create"];
const { router, otd, tm, mixes, play, shares } = vi.hoisted(() => ({
  router: { push: vi.fn(), replace: vi.fn() },
  otd: { get: vi.fn() },
  shares: { list: vi.fn() },
  tm: { coverage: vi.fn(), savePreferences: vi.fn() },
  mixes: { saveOnThisDay: vi.fn() },
  play: vi.fn(() => true),
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/time-machine/on-this-day", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: play }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/lib/timemachine/on-this-day", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/on-this-day")>();
  return { ...actual, onThisDayApi: otd };
});
vi.mock("@/lib/timemachine/mixes", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/mixes")>();
  return { ...actual, mixesApi: { ...actual.mixesApi, ...mixes } };
});
vi.mock("@/lib/timemachine/shares", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/shares")>();
  return { ...actual, sharesApi: { ...actual.sharesApi, ...shares } };
});
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>,
  );
}

const counts = { plays: 0, events: 0, listened_ms: 0, unknown_durations: 0, recordings: 0, items: [] };
const year = (y: number, over: Partial<OnThisDayYear> = {}): OnThisDayYear => ({
  year: y,
  date: `${y}-12-13`,
  years_ago: 2026 - y,
  mapped_from_leap_day: false,
  exact: { ...counts, plays: 4, events: 4, recordings: 2, listened_ms: 600_000, items: [tmItem(0, { evidence: { kinds: ["played"], plays: 3 } }), tmReference(1, "file_missing")] },
  nearby: null,
  albums: [],
  artists: [],
  sessions: [],
  playlists: [],
  favorites: { items: [], albums: [], artists: [] },
  ...over,
});
const answer = (over: Partial<OnThisDay> = {}): OnThisDay => ({
  day: "2026-12-13",
  window: 3,
  tz: "UTC",
  today: "2026-12-13",
  first_known: "2022-01-10",
  years: [
    year(2025, {
      nearby: { ...counts, plays: 2, recordings: 1, from: "2025-12-10", to: "2025-12-16", items: [tmItem(5)] },
      playlists: [{ id: "p1", name: "Winter", created: true, changes: 1 }],
      sessions: [{ id: "s1", day: "2025-12-13", start: "2025-12-13T20:00:00Z", end: "2025-12-13T21:00:00Z", approximate: false, approximate_reasons: [], events: 4, plays: 4, listened_ms: 600_000, unknown_durations: 0, recordings: 2, sources: [{ key: "native", name: "Played in Sonara" }], device_label: "Kitchen", gap_min: 30, truncated: false, reconstructed: true, reason: "Reconstructed." }],
    }),
    year(2023),
  ],
  hidden: 0,
  skipped: 0,
  warnings: [],
  ...over,
});

beforeEach(() => {
  search = new URLSearchParams();
  for (const fn of [otd.get, tm.coverage, tm.savePreferences, mixes.saveOnThisDay, play, shares.list, ...Object.values(router)]) fn.mockReset();
  shares.list.mockResolvedValue({ items: [], next_cursor: null, allow_sharing: true });
  usePlayerStore.setState({ ...initialPlayerData });
  tm.coverage.mockResolvedValue({ sources: [{ key: "native", kind: "native", name: "Sonara", included: true, first_day: "2022-01-10", last_day: "2026-12-13" }], pauses: [] });
});

describe("On This Day", () => {
  it("shows each year apart, nearby plays apart, and why other years are missing", async () => {
    otd.get.mockResolvedValue(answer());
    wrap(<OnThisDayPage />);
    const years = await screen.findAllByTestId("otd-year");
    expect(years.map((y) => y.dataset.year)).toEqual(["2025", "2023"]);
    expect(within(years[0]).getByRole("heading", { name: "2025 · 1 year ago" })).toBeInTheDocument();
    expect(within(years[0]).getByText("Played 3 times that day")).toBeInTheDocument();
    expect(within(years[0]).getByTestId("otd-nearby")).toHaveTextContent("In the days around it");
    expect(within(years[0]).getByRole("link", { name: "Winter" })).toHaveAttribute("href", "/playlists/p1");
    expect(within(years[0]).getByRole("link", { name: "20:00 – 21:00 · 4 plays" })).toHaveAttribute("href", "/time-machine/sessions/s1");
    const missing = await screen.findByTestId("otd-missing");
    expect(missing).toHaveTextContent("2024: Sonara’s history covers the date and no plays were recorded on or near it.");
    expect(missing).toHaveTextContent("2022");
    expect(otd.get).toHaveBeenCalledWith({ date: null, window: null });
  });

  it("plays a year and keeps the day as a soundtrack and a playlist", async () => {
    otd.get.mockResolvedValue(answer());
    mixes.saveOnThisDay.mockResolvedValue({ mix: { id: "m1", name: "On This Day" }, snapshot: null, playlist: { playlist_id: "pl", added: 2, unmatched: 0, skipped: [], hidden: 0 } });
    const user = userEvent.setup();
    wrap(<OnThisDayPage />);
    const years = await screen.findAllByTestId("otd-year");
    await user.click(within(years[1]).getByRole("button", { name: "Play 13 December 2023" }));
    expect(play).toHaveBeenCalledWith([expect.objectContaining({ id: "t0" })], 0, expect.objectContaining({ context: { type: "timemachine", id: "on-this-day:2023-12-13" } }));
    await user.click(screen.getByTestId("otd-keep"));
    await waitFor(() => expect(mixes.saveOnThisDay).toHaveBeenCalledWith({ date: "2026-12-13", window: 3, include_nearby: false, max_tracks: 50 }));
    expect(router.push).toHaveBeenCalledWith("/time-machine/soundtracks/m1");
  });

  it("changes the date and the nearby days in the address", async () => {
    otd.get.mockResolvedValue(answer());
    const user = userEvent.setup();
    wrap(<OnThisDayPage />);
    const input = await screen.findByTestId("otd-date");
    fireEvent.change(input, { target: { value: "2026-07-04" } });
    await user.click(screen.getByRole("button", { name: "Show" }));
    expect(router.replace).toHaveBeenCalledWith("/time-machine/on-this-day?date=2026-07-04", { scroll: false });
  });

  it("shares today's On This Day, but not another date's", async () => {
    otd.get.mockResolvedValue(answer());
    const { unmount } = wrap(<OnThisDayPage />);
    expect(await screen.findByTestId("timemachine-share")).toHaveTextContent("Share");
    unmount();
    search = new URLSearchParams("date=2026-07-04");
    otd.get.mockResolvedValue(answer({ day: "2026-07-04" }));
    wrap(<OnThisDayPage />);
    expect(await screen.findByTestId("otd-keep")).toBeInTheDocument();
    await waitFor(() => expect(shares.list).toHaveBeenCalled());
    expect(screen.queryByTestId("timemachine-share")).toBeNull();
  });

  it("offers to turn Time Machine on when it's off", async () => {
    otd.get.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "person" } }));
    wrap(<OnThisDayPage />);
    expect(await screen.findByTestId("timemachine-turn-on")).toBeInTheDocument();
  });
});
