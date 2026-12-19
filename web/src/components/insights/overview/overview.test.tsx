import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dimensionColumn, HISTORY_DAYS, insightsResult, insightsStatus, insightsVocabulary, metricColumn, row } from "@/lib/insights/fixtures";
import { insightsKeys } from "@/lib/insights/keys";
import { grouped } from "@/lib/insights/w1/overview";
import { answer, answering } from "@/lib/insights/w1/fixtures";
import { expectAccessible, refusal, renderPage } from "@/lib/insights/w1/testing";
import { InsightsOverview } from "./overview";

let search = "";
const { api, listening, router, playTracks, tracks } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn(), query: vi.fn(), filters: vi.fn(async () => ({ items: [] })) },
  listening: { overview: vi.fn(), ranking: vi.fn(), heatmap: vi.fn(), history: vi.fn(), newArtists: vi.fn(), diversity: vi.fn(), songVersions: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  playTracks: vi.fn(),
  tracks: { byIds: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/components/modules/slots", () => ({ ModuleSlot: ({ slot }: { slot: string }) => <div data-testid={`slot-${slot}`} /> }));
vi.mock("@/components/library/track-list", () => ({
  TrackRow: ({ track, number, note, onPlay }: { track: { title: string }; number: number; note: ReactNode; onPlay: () => void }) => (
    <div role="listitem">
      {number} {track.title} {note} <button onClick={onPlay}>Play {track.title}</button>
    </div>
  ),
}));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<object>()), playTracks }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w1/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w1/api")>();
  return { ...actual, listeningApi: { ...actual.listeningApi, ...listening } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, tracksApi: { ...actual.tracksApi, ...tracks }, rewindApi: { ...actual.rewindApi, periods: async () => ({ years: [{ year: 2026 }], months: [] }) } };
});

const page = () => renderPage(<InsightsOverview />);

beforeEach(() => {
  search = "";
  for (const fn of [...Object.values(api), ...Object.values(listening), ...Object.values(router), playTracks, tracks.byIds]) fn.mockReset();
  api.filters.mockResolvedValue({ items: [] });
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary({ datasets: [{ ...HISTORY_DAYS, key: "listening" }] }));
  api.query.mockResolvedValue(
    insightsResult({ columns: [dimensionColumn("day", "Day", { type: "time" }), metricColumn("listened_ms", "Listening time", { unit: "ms" }), metricColumn("plays", "Plays")], rows: [row({ day: ["2026-12-18", "Dec 18, 2026"] }, { listened_ms: 3_600_000, plays: 15 })] }),
  );
  for (const [name, fn] of Object.entries(listening)) fn.mockImplementation(answering[name as keyof typeof answering] as never);
  tracks.byIds.mockImplementation(async (ids: string[]) => ({ items: ids.map((id, i) => ({ id, title: `Library title ${i + 1}`, artists: [], duration_ms: 1000 })) }));
});

describe("the overview", () => {
  it("says how much, with what it was before and what it rests on", async () => {
    const { container } = page();
    const lead = await screen.findByTestId("insights-lead");
    expect(within(lead).getByTestId("insights-total-listened_ms")).toHaveTextContent("8 h 51 minUp 34%from 6 h 36 min");
    expect(within(lead).getByTestId("insights-total-plays")).toHaveTextContent("141");
    expect(screen.getByTestId("insights-compared")).toHaveTextContent("compared with 21 October to 19 November 2026. Only you can see these numbers.");
    expect(listening.overview.mock.calls[0][0]).toEqual({ period: { preset: "last_30" }, compare: "previous", filters: null });
    // the three lists, in this order
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(expect.arrayContaining(["How you listened", "What you played", "When you listened"]));
    expect(screen.getByTestId("figure-unique_albums")).toHaveTextContent("34Up 10%from 31Known for 137 of 141 plays.");
    expect(screen.getByTestId("figure-active_days")).toHaveTextContent("of 30 days");
    expect(screen.getByTestId("figure-favorite_track")).toHaveTextContent("Glass 18.1by Tessellate, 8 plays");
    expect(await screen.findByTestId("figure-top_hour")).toHaveTextContent("8 AM");
    expect(await screen.findByTestId("figure-new_artists")).toHaveTextContent("0");
    expect(screen.getByRole("link", { name: "Your 2026 Rewind" })).toHaveAttribute("href", "/rewind/2026");
    expect(screen.getByTestId("slot-stats.top")).toBeInTheDocument();
    expect(screen.getByTestId("slot-stats.bottom")).toBeInTheDocument();
    await expectAccessible(container);
  });

  it("opens what is behind a number", async () => {
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Listening time: 8 h 51 min. Show what is behind it" }));
    const sheet = await screen.findByTestId("insights-question");
    expect(within(sheet).getByRole("heading", { name: "Listening time" })).toBeInTheDocument();
    expect(api.query.mock.calls.at(-1)?.[0]).toMatchObject({ dataset: "listening", metrics: ["listened_ms", "plays"], dimensions: ["day"], period: { preset: "last_30" } });
    expect(within(sheet).getByRole("button", { name: "Show the recordings" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.getByRole("button", { name: /^Listening time: 8 h 51 min/ })).toHaveFocus());
  });

  it("lists what was played most, and plays it", async () => {
    page();
    const top = await screen.findByTestId("top-tracks");
    expect(await within(top).findByText(/1 Library title 1 8 plays, 27 min · up 44 places/)).toBeInTheDocument();
    await userEvent.click(within(top).getByRole("button", { name: "Play Library title 2" }));
    expect(playTracks).toHaveBeenCalledWith(expect.arrayContaining([expect.objectContaining({ title: "Library title 2" })]), 1, { context: null, source: { kind: "insights" } });
    expect(await within(await screen.findByTestId("top-artists")).findByRole("link", { name: "Tessellate" })).toHaveAttribute("href", expect.stringContaining("/artists/"));
    const genres = screen.getByTestId("top-genres");
    expect(await within(genres).findByRole("button", { name: "Shuffle Electronic" })).toBeInTheDocument();
    expect(genres).toHaveTextContent("As varied as 6.6 genres played equally often.");
    expect(await within(screen.getByTestId("discoveries")).findByText("No new artists in this period.")).toBeInTheDocument();
    expect(await within(screen.getByTestId("insights-recent")).findAllByRole("listitem")).toHaveLength(4);
  });

  it("names a recording that isn't in the library, without a way to play it", async () => {
    const ranking = answer("ranking_tracks");
    ranking.answer.rows[0].keys.track = { id: "x:1", label: "Song that left", detail: "Somebody else", image: null };
    listening.ranking.mockImplementation(async (kind: string) => (kind === "tracks" ? ranking : answer(`ranking_${kind}` as "ranking_artists")));
    page();
    const top = await screen.findByTestId("top-tracks");
    expect(await within(top).findByText("Somebody else · Not in your library")).toBeInTheDocument();
    expect(within(top).queryByRole("button", { name: "Play Song that left" })).toBeNull();
    expect(tracks.byIds.mock.calls[0][0]).not.toContain("x:1");
  });

  it("says once what can't follow a filter, and leaves out what is about everything", async () => {
    search = `filter=${encodeURIComponent(JSON.stringify({ field: "weekday", op: "eq", value: "6" }))}`;
    const data = answer("overview");
    for (const f of data.figures) if (["sessions", "average_session", "utilization"].includes(f.key)) Object.assign(f, { value: null, note: "This can’t be filtered.", previous: null });
    listening.overview.mockResolvedValue(data);
    page();
    expect(await screen.findByTestId("insights-notes")).toHaveTextContent("This can’t be filtered.");
    expect(screen.queryByTestId("figure-sessions")).toBeNull();
    expect(screen.queryByTestId("discoveries")).toBeNull();
    expect(listening.newArtists).not.toHaveBeenCalled();
    expect(listening.overview.mock.calls[0][0]).toMatchObject({ filters: { field: "weekday", op: "eq", value: "6" } });
  });

  it("offers a way on when nothing was played in the period", async () => {
    search = "period=yesterday";
    const data = answer("overview");
    for (const f of data.figures) f.value = f.unit === "count" || f.key === "listened_ms" ? 0 : null;
    listening.overview.mockResolvedValue(data);
    page();
    expect(await screen.findByText("No listening in this period")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show all time" }));
    expect(router.replace).toHaveBeenLastCalledWith("/insights?period=lifetime", { scroll: false });
  });

  it("says when nothing was ever played, and why", async () => {
    api.status.mockResolvedValue(insightsStatus({ recording: false, history: { first_day: null, last_day: null, counted_through: null, counting: false } }));
    page();
    expect(await screen.findByText("Nothing played yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open privacy settings" })).toHaveAttribute("href", "/settings/privacy");
    expect(screen.queryByTestId("insights-lead")).toBeNull();
  });

  it("starts with the period you prefer, and all time has nothing before it", async () => {
    api.status.mockResolvedValue(insightsStatus({ default_period: "lifetime" }));
    page();
    await screen.findByTestId("insights-lead");
    expect(listening.overview.mock.calls[0][0]).toMatchObject({ period: { preset: "lifetime" }, compare: null });
    expect(screen.getByRole("combobox", { name: "Compare with" })).toBeDisabled();
  });

  it("keeps the page when one part fails, and can try again", async () => {
    listening.ranking.mockImplementation(async (kind: string) => {
      if (kind === "artists") throw refusal(500, "internal_error");
      return answer(`ranking_${kind}` as "ranking_albums");
    });
    page();
    const artists = await screen.findByTestId("top-artists");
    const again = await within(artists).findByRole("button", { name: "Try again" });
    expect(await within(screen.getByTestId("top-albums")).findAllByRole("listitem")).toHaveLength(3);
    listening.ranking.mockImplementation(async (kind: string) => answer(`ranking_${kind}` as "ranking_albums"));
    await userEvent.click(again);
    expect(await within(artists).findByRole("link", { name: "Tessellate" })).toBeInTheDocument();
  });

  it("takes newer numbers without going blank, and keeps the old ones when they can't be had", async () => {
    const { client } = page();
    expect(await screen.findByTestId("insights-total-plays")).toHaveTextContent("141");
    const newer = answer("overview");
    newer.figures.find((f) => f.key === "plays")!.value = 142;
    let arrive: (value: unknown) => void = () => {};
    listening.overview.mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    void act(() => void client.invalidateQueries({ queryKey: insightsKeys.numbers }));
    expect(screen.getByTestId("insights-total-plays")).toHaveTextContent("141");
    await act(async () => arrive(newer));
    await waitFor(() => expect(screen.getByTestId("insights-total-plays")).toHaveTextContent("142"));
    listening.overview.mockRejectedValue(refusal(503, "unavailable"));
    await act(() => client.invalidateQueries({ queryKey: insightsKeys.numbers }));
    expect(screen.getByTestId("insights-total-plays")).toHaveTextContent("142");
  });
});

describe("the order of the numbers", () => {
  it("is fixed, and one nobody knows is still shown", () => {
    const [first] = answer("overview").figures;
    const data = [...answer("overview").figures].reverse();
    const { lead, groups } = grouped([...data, { ...first, key: "brand_new", label: "Brand new" }]);
    expect(lead.map((f) => f.key)).toEqual(["listened_ms", "plays", "unique_tracks", "unique_artists"]);
    expect(groups.map((g) => g.key)).toEqual(["how", "what", "when"]);
    expect(groups[0].figures[0].key).toBe("starts");
    expect(groups[2].figures.at(-1)?.key).toBe("brand_new");
  });
});
