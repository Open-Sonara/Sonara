import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { ForgottenItem, ForgottenPage } from "@/lib/timemachine/forgotten";
import type { Journey } from "@/lib/timemachine/journeys";
import type { MissingItem, MissingPage } from "@/lib/timemachine/missing";
import { tmItem, tmReference } from "../shared/test-fixtures";

let permissions: string[] = ["library.stream", "library.view", "playlists.create", "vault.use"];
let built = new Set<string>(["forgotten", "artists", "playlists", "rewind", "firstListens"]);

const { tm, forgotten, journeys, missing, discovery, toast } = vi.hoisted(() => ({
  tm: { preferences: vi.fn(), job: vi.fn() },
  forgotten: { list: vi.fn(), dismiss: vi.fn(), restore: vi.fn(), exclude: vi.fn(), recompute: vi.fn(), removeExclusion: vi.fn() },
  journeys: { journey: vi.fn(), artists: vi.fn(), hasHistory: vi.fn(), generate: vi.fn(), get: vi.fn(), eras: vi.fn() },
  missing: { list: vi.fn(), ignore: vi.fn(), wishlist: vi.fn(), removeExclusion: vi.fn(), candidates: vi.fn(), approve: vi.fn(), addRequirement: vi.fn() },
  discovery: { findSource: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, features: null }) }));
vi.mock("@/lib/timemachine/nav", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/nav")>();
  return { ...actual, timeMachinePageBuilt: (key: string) => built.has(key) };
});
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});
vi.mock("@/lib/timemachine/forgotten", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/forgotten")>();
  return { ...actual, forgottenApi: forgotten };
});
vi.mock("@/lib/timemachine/journeys", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/journeys")>();
  return { ...actual, journeysApi: { journey: journeys.journey, artists: journeys.artists, hasHistory: journeys.hasHistory }, journeyMixApi: { generate: journeys.generate, get: journeys.get }, erasApi: { list: journeys.eras } };
});
vi.mock("@/lib/timemachine/missing", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/missing")>();
  return { ...actual, missingApi: missing };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, discoveryApi: { ...actual.discoveryApi, ...discovery } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const prefs = { forgotten: { min_plays: 10, min_days_since: 180, max_recent_plays: 1, recent_days: 90, min_affinity: 0, periods: [] } };

function favorite(position: number, over: Partial<ForgottenItem["forgotten"]> = {}): ForgottenItem {
  return {
    ...tmItem(position, { evidence: { kinds: ["played"], plays: 80, peak: { start: "2017-03", end: "2018-02", plays: 80 }, last_played_on: "2019-05-03", days_since: 2000, recent_plays: 0, playlists: 2 } }),
    forgotten: { id: `f${position}`, state: "candidate", score: 1, uncertain: false, uncertain_reason: null, uncertain_message: null, surfaced_at: null, rediscovered_at: null, dismissed_at: null, computed_at: null, ...over },
  };
}

function page<T, O extends object = object>(items: T[], over: O = {} as O) {
  return { items, total: items.length, hidden: 0, offset: 0, limit: 50, computed_at: "2026-12-12T10:00:00Z", pending: false, job_id: null, period: null, warnings: [], ...over };
}

beforeEach(() => {
  permissions = ["library.stream", "library.view", "playlists.create", "vault.use"];
  built = new Set(["forgotten", "artists", "playlists", "rewind", "firstListens"]);
  for (const group of [tm, forgotten, journeys, missing, discovery, toast]) for (const fn of Object.values(group)) fn.mockReset();
  tm.preferences.mockResolvedValue(prefs);
});

describe("Forgotten favorites", () => {
  it("shows each favorite's evidence and the thresholds, and dismisses with undo", async () => {
    const { ForgottenFavorites } = await import("../forgotten/forgotten-page");
    forgotten.list.mockResolvedValue(page([favorite(0), favorite(1)], { uncertain: null }) as ForgottenPage);
    forgotten.dismiss.mockResolvedValue({});
    forgotten.restore.mockResolvedValue({});
    wrap(<ForgottenFavorites />);
    const evidence = await screen.findAllByTestId("timemachine-forgotten-evidence");
    expect(evidence[0]).toHaveTextContent("Played 80 times from March 2017 to February 2018");
    expect(evidence[0]).toHaveTextContent("No plays in the last 90 days");
    expect(evidence[0]).toHaveTextContent("In 2 of your playlists");
    expect(screen.getByTestId("timemachine-forgotten-thresholds")).toHaveTextContent("at least 10 times, not in the last 180 days");
    expect(screen.queryByText(/you forgot/i)).toBeNull();
    // the selected filter tab controls the panel the list is in
    const tab = screen.getByRole("tab", { selected: true });
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", tab.getAttribute("aria-controls"));
    expect(screen.getByRole("tabpanel")).toContainElement(evidence[0]);
    await userEvent.click(screen.getAllByRole("button", { name: "Dismiss Song t0" })[0]);
    await waitFor(() => expect(forgotten.dismiss).toHaveBeenCalledWith("t:t0"));
    const [, options] = toast.success.mock.calls[0] as [string, { action: { onClick: () => void } }];
    options.action.onClick();
    await waitFor(() => expect(forgotten.restore).toHaveBeenCalledWith("t:t0"));
  });

  it("says when recent listening may be missing", async () => {
    const { ForgottenFavorites } = await import("../forgotten/forgotten-page");
    const message = "Listening history is turned off, so recent plays aren't recorded.";
    forgotten.list.mockResolvedValue(page([favorite(0, { uncertain: true, uncertain_reason: "history_off", uncertain_message: message })], { uncertain: { reason: "history_off", message } }) as ForgottenPage);
    wrap(<ForgottenFavorites />);
    expect(await screen.findByTestId("timemachine-forgotten-uncertain")).toHaveTextContent(message);
    expect(screen.getByTestId("timemachine-forgotten-evidence")).toHaveTextContent("Not certain:");
  });

  it("leaves one out of Time Machine after confirming, with undo", async () => {
    const { ForgottenFavorites } = await import("../forgotten/forgotten-page");
    forgotten.list.mockResolvedValue(page([favorite(0)], { uncertain: null }) as ForgottenPage);
    forgotten.exclude.mockResolvedValue({ recording_key: "t:t0", excluded: true, exclusion_id: "x1" });
    forgotten.removeExclusion.mockResolvedValue(undefined);
    wrap(<ForgottenFavorites />);
    await userEvent.click(await screen.findByRole("button", { name: "Leave Song t0 out of Time Machine" }));
    await userEvent.click(screen.getByRole("button", { name: "Leave it out" }));
    await waitFor(() => expect(forgotten.exclude).toHaveBeenCalledWith("t:t0"));
    const [, options] = toast.success.mock.calls[0] as [string, { action: { onClick: () => void } }];
    options.action.onClick();
    await waitFor(() => expect(forgotten.removeExclusion).toHaveBeenCalledWith("x1"));
  });

  it("shows Time Machine off instead of an error", async () => {
    const { ForgottenFavorites } = await import("../forgotten/forgotten-page");
    forgotten.list.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason: "person" } }));
    wrap(<ForgottenFavorites />);
    expect(await screen.findByText("You turned Time Machine off")).toBeInTheDocument();
  });
});

describe("Overview panel", () => {
  it("features a favorite and the ones played again", async () => {
    const { PANELS } = await import("../overview/w2");
    const Panel = PANELS.rediscovered;
    wrap(<Panel data={{ recent: [favorite(1, { state: "rediscovered" })], recent_total: 1, featured: favorite(0), candidates: 7 }} overview={{ today: "2026-12-13", tz: "UTC", data_version: 1, status: "ready", pinned: false, blocks: [] }} />);
    const panel = screen.getByTestId("timemachine-rediscovered");
    expect(within(panel).getByText("One you played a lot and not for a long time:")).toBeInTheDocument();
    expect(within(panel).getByText("You played one of them again recently:")).toBeInTheDocument();
    expect(within(panel).getByTestId("timemachine-rediscovered-link")).toHaveTextContent("All 7 forgotten favorites");
  });
});

const journey = (over: Partial<Journey> = {}): Journey => ({
  artist: { id: "a1", name: "Björk" },
  plays: 120,
  listened_ms: 3_600_000,
  recordings: 9,
  first_known_listen: { day: "2017-11-02", precision: "day", recording_key: "t:t0" },
  last_known_listen: { day: "2018-06-10", precision: "second", recording_key: "t:t1" },
  timeline: [
    { month: "2017-11", plays: 40, listened_ms: 0, recordings: 3 },
    { month: "2017-12", plays: 0, listened_ms: 0, recordings: 0 },
    { month: "2018-01", plays: 0, listened_ms: 0, recordings: 0 },
    { month: "2018-02", plays: 0, listened_ms: 0, recordings: 0 },
    { month: "2018-03", plays: 80, listened_ms: 0, recordings: 6 },
  ],
  top_recordings: [tmItem(0), tmItem(1)],
  top_albums: [{ id: "al1", title: "Homogenic", plays: 60, listened_ms: 0, release: "1997", first_known_listen: { day: "2017-11-02", precision: "day" } }],
  peak_quarter: { label: "2018 Q1", start: "2018-01", end: "2018-03", plays: 80, period: "range:2018-01-01..2018-03-31" },
  years: [
    { year: 2017, plays: 40, change: null },
    { year: 2018, plays: 80, change: "more" },
  ],
  version_types: [{ slug: "live", plays: 5 }],
  forgotten: [],
  releases_after_last_listen: [{ release_group_id: "rg", title: "Fossora", date: "2022-09-30", date_precision: "day", primary_type: "album", lifecycle: "released", album_id: null, listened: false, label: "Released after your last known listen" }],
  release_chronology: [],
  discovery_chronology: [],
  modes: { history: ["t:t0"], introduction: ["t:t0"], favorite_era: [], forgotten: [] },
  labels: { releases_after_last_listen: "Released after your last known listen" },
  ...over,
});

describe("Artist journey", () => {
  it("shows the timeline with a summary, the peak, quiet stretches and releases since", async () => {
    const { JourneyPage } = await import("../artists/journey-page");
    journeys.journey.mockResolvedValue(journey());
    journeys.eras.mockResolvedValue({ items: [{ id: "e1", spec: "era:e1", title: "Björk era", start_day: "2018-01-01", end_day: "2018-06-30", status: "accepted", signals: { top_artists: { items: [{ key: "a1", label: "Björk", plays: 80, share: 0.4 }] } } }] });
    wrap(<JourneyPage artistId="a1" />);
    expect(await screen.findByRole("heading", { name: "Your history with Björk" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Plays per month from November 2017 to March 2018; the most in March 2018 \(80 plays\)/ })).toBeInTheDocument();
    expect(screen.getByTestId("timemachine-journey-peak")).toHaveTextContent("January 2018 to March 2018 (80 plays)");
    expect(screen.getByTestId("timemachine-journey-quiet")).toHaveTextContent("No known plays from December 2017 to February 2018 (3 months); back in March 2018.");
    expect(screen.getByTestId("timemachine-journey-releases")).toHaveTextContent("Fossora");
    expect(await screen.findByTestId("timemachine-journey-eras")).toHaveTextContent("Björk era");
    // only modes with recordings are offered
    expect(screen.getByTestId("timemachine-journey-mode-history")).toBeInTheDocument();
    expect(screen.queryByTestId("timemachine-journey-mode-favorite_era")).toBeNull();
  });

  it("makes a soundtrack from a mode and offers to play it", async () => {
    const { JourneyPage } = await import("../artists/journey-page");
    journeys.journey.mockResolvedValue(journey());
    journeys.eras.mockResolvedValue({ items: [] });
    journeys.generate.mockResolvedValue({ mix: { id: "m1", name: "Björk: My history with this artist" }, snapshot: { items: [tmItem(0)], total: 1, hidden: 0 } });
    wrap(<JourneyPage artistId="a1" />);
    await userEvent.click(await screen.findByTestId("timemachine-journey-mode-history"));
    await waitFor(() => expect(journeys.generate).toHaveBeenCalledWith("a1", "history", "Björk: My history with this artist"));
    expect(await screen.findByTestId("timemachine-journey-mix")).toHaveTextContent("Kept in your soundtracks");
  });

  it("says when there are no known plays, without inventing any", async () => {
    const { JourneyPage } = await import("../artists/journey-page");
    journeys.journey.mockResolvedValue(journey({ plays: 0, timeline: [], top_recordings: [], first_known_listen: null, last_known_listen: null }));
    wrap(<JourneyPage artistId="a1" />);
    expect(await screen.findByText("No known plays of Björk")).toBeInTheDocument();
  });
});

describe("Artist page link", () => {
  it("appears only with known plays and once the section is built", async () => {
    const { ArtistHistoryLink } = await import("../artists/artist-history-link");
    journeys.hasHistory.mockResolvedValue({ artist_id: "a1", has_history: true });
    const { unmount } = wrap(<ArtistHistoryLink artistId="a1" />);
    expect(await screen.findByTestId("artist-your-history")).toHaveAttribute("href", "/time-machine/artists/a1");
    expect(journeys.journey).not.toHaveBeenCalled();
    unmount();
    journeys.hasHistory.mockResolvedValue({ artist_id: "a2", has_history: false });
    const second = wrap(<ArtistHistoryLink artistId="a2" />);
    await waitFor(() => expect(journeys.hasHistory).toHaveBeenCalledWith("a2"));
    expect(screen.queryByTestId("artist-your-history")).toBeNull();
    second.unmount();
    built = new Set();
    journeys.hasHistory.mockClear();
    wrap(<ArtistHistoryLink artistId="a3" />);
    expect(journeys.hasHistory).not.toHaveBeenCalled();
  });
});

function missingItem(position: number, actions: MissingItem["actions"]): MissingItem {
  return {
    ...tmReference(position, "deleted"),
    missing: { reason: "deleted", reason_label: "Deleted from your library", plays: 12, listened_ms: 0, first_played_on: "2019-01-01", last_played_on: "2019-02-01", alternatives: [] },
    actions,
  };
}

describe("Missing recordings", () => {
  it("offers only the actions the server lists, through their pages, and ignores with undo", async () => {
    const { MissingRecordings } = await import("../missing/missing-page");
    const key = "s:00000000000000000000000000000000";
    missing.list.mockResolvedValue(
      page(
        [
          missingItem(0, [
            { action: "search", method: "GET", path: "/search", query: { q: "Gone 0 Someone 0" } },
            { action: "wishlist", method: "POST", path: `/timemachine/missing-recordings/${key}/wishlist` },
            { action: "ignore", method: "POST", path: `/timemachine/missing-recordings/${key}/ignore` },
          ]),
        ],
        { reasons: { deleted: 1 } },
      ) as MissingPage,
    );
    missing.wishlist.mockResolvedValue({ recording_key: key, wishlist: { id: "w" } });
    missing.ignore.mockResolvedValue({ recording_key: key, ignored: true, exclusion_id: "x9" });
    missing.removeExclusion.mockResolvedValue(undefined);
    wrap(<MissingRecordings />);
    const row = await screen.findByTestId("timemachine-reference-row");
    expect(row).toHaveTextContent("Played 12 times");
    await userEvent.click(within(row).getByRole("button", { name: "Options for Gone 0" }));
    expect(await screen.findByRole("menuitem", { name: "Search the library" })).toHaveAttribute("href", "/search?q=Gone%200%20Someone%200");
    expect(screen.queryByRole("menuitem", { name: /collection/i })).toBeNull();
    await userEvent.click(screen.getByRole("menuitem", { name: "Add to wishlist" }));
    await waitFor(() => expect(missing.wishlist).toHaveBeenCalledWith(key));
    await userEvent.click(within(row).getByRole("button", { name: "Options for Gone 0" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Ignore (leave out of this list)" }));
    await waitFor(() => expect(missing.ignore).toHaveBeenCalledWith(key));
    const [, options] = toast.success.mock.calls[1] as [string, { action: { onClick: () => void } }];
    options.action.onClick();
    await waitFor(() => expect(missing.removeExclusion).toHaveBeenCalledWith("x9"));
  });
});
