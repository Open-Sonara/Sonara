import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { blendAccess, blendDetail, blendItem } from "@/lib/blend/fixtures";
import { isoDay, type BlendEvolution, type BlendGroup, type BlendRecap, type BlendStatistics, type Influence, type PlaylistOnDay, type SnapshotView } from "@/lib/blend/history";
import type { BlendPlaylistHead } from "@/lib/blend/items";
import type { BlendJob } from "@/lib/blend/types";
import { expectAccessible } from "@/lib/insights/w4/testing";
import { EvolutionPage } from "./evolution-page";
import { InfluencePage } from "./influence-page";
import { RecapView } from "./rewind";
import { StatisticsPage } from "./statistics-page";
import { TimeMachinePage } from "./time-machine-page";

const { history, blends, toast } = vi.hoisted(() => ({
  history: {
    statistics: vi.fn(),
    influence: vi.fn(),
    influencePage: vi.fn(),
    evolution: vi.fn(),
    at: vi.fn(),
    reconstruct: vi.fn(),
    recaps: vi.fn(),
    recap: vi.fn(),
    snapshots: vi.fn(),
    snapshot: vi.fn(),
    keep: vi.fn(),
    removeSnapshot: vi.fn(),
    savePlaylist: vi.fn(),
  },
  blends: { jobs: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/blends/x/history" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "playlists.create"] } }), useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "playlists.create"] }) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/lib/blend/history", async (original) => {
  const actual = await original<typeof import("@/lib/blend/history")>();
  return { ...actual, historyApi: history };
});
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});

const render = (ui: ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );

const ANON = "m-anonymous-0000";
const you = { member_id: "m-you", name: "You", color: 0, you: true };
const ben = { member_id: "m-ben", name: "Ben", color: 1, you: false };

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const daysAgo = (n: number) => isoDay(new Date(Date.now() - n * 86_400_000));

beforeEach(() => {
  for (const fn of [...Object.values(history), ...Object.values(blends), ...Object.values(toast)]) fn.mockReset();
});

// --- Time Machine --------------------------------------------------------------------------------------------------------

const head = (over: Partial<BlendPlaylistHead> = {}): BlendPlaylistHead => ({
  id: "s1",
  number: 4,
  kind: "reconstructed",
  title: null,
  trigger: null,
  trigger_label: null,
  mode: null,
  weighting: null,
  created_at: "2027-01-30T10:00:00Z",
  current: false,
  current_from: null,
  current_to: null,
  keep: false,
  period: { spec: "2026-12", kind: "month", label: "December 2026", first_day: "2026-12-01", last_day: "2026-12-31", focus: "shared", note: "Reconstructed from listening history, not a past playlist" },
  coverage: { participants: 2, of: 3, sufficient: 1, partial: 1, none: 1 },
  tracks: 2,
  new: null,
  left: null,
  duration_ms: null,
  warnings: [],
  ...over,
});
const view = (over: Partial<SnapshotView> = {}): SnapshotView => ({ snapshot: null, shares: null, items: [blendItem(1), blendItem(2)], hidden: 0, skipped: 0, warnings: [], ...over });
const job = (over: Partial<BlendJob> = {}): BlendJob => ({
  id: "job-1",
  blend_id: "b",
  kind: "reconstruct",
  label: "Reconstructing",
  status: "queued",
  trigger: null,
  origin: "user",
  yours: true,
  step: null,
  waiting_for: null,
  progress: {},
  result: {},
  error: null,
  cancel_requested: false,
  created_at: "2027-01-30T10:00:00Z",
  started_at: null,
  finished_at: null,
  ...over,
} as BlendJob);

describe("Time Machine", () => {
  const evolution = { reconstruct: { focuses: [{ id: "shared", label: "Shared favorites", description: "What at least two of you played a lot." }], note: "" } };

  it("shows the playlist of a day with the server's note, and says when it was the real one", async () => {
    history.snapshots.mockResolvedValue({ items: [], next_cursor: null });
    history.evolution.mockResolvedValue(evolution);
    const day: PlaylistOnDay = {
      day: daysAgo(5),
      basis: "snapshot",
      note: "The playlist as it was at the end of that day.",
      days_away: 0,
      snapshot: { id: "s0", number: 2, kind: "generated", title: null, current_from: "2027-01-08T09:00:00Z", current_to: "2027-01-12T09:00:00Z" },
      items: [blendItem(1)],
      hidden: 1,
    };
    history.at.mockResolvedValue(day);
    const user = userEvent.setup();
    render(<TimeMachinePage blend={blendDetail({ created_at: `${daysAgo(10)}T00:00:00Z` })} />);
    const box = await screen.findByTestId("time-machine-day");
    const input = within(box).getByLabelText("Day");
    expect(input).toHaveAttribute("min", daysAgo(10));
    fireEvent.change(input, { target: { value: daysAgo(5) } });
    await user.click(within(box).getByRole("button", { name: "Show" }));
    expect(await screen.findByTestId("time-machine-day-note")).toHaveTextContent("The playlist as it was at the end of that day.");
    const result = screen.getByTestId("time-machine-day-result");
    expect(result).toHaveTextContent("This was the Blend’s playlist then");
    expect(result).toHaveTextContent("1 track is hidden by your library restrictions.");
    expect(within(result).getAllByRole("button", { name: /^Play / }).length).toBeGreaterThan(0);
    expect(history.at).toHaveBeenCalledWith(expect.any(String), daysAgo(5));
  });

  it("offers the days of the Blend's time zone, so one made today can be looked at today wherever the browser is", async () => {
    history.snapshots.mockResolvedValue({ items: [], next_cursor: null });
    history.evolution.mockResolvedValue(evolution);
    const now = new Date();
    for (const timezone of ["Pacific/Kiritimati", "Pacific/Pago_Pago"]) {
      const view = render(<TimeMachinePage blend={blendDetail({ created_at: now.toISOString(), timezone })} />);
      const input = within(await screen.findByTestId("time-machine-day")).getByLabelText("Day");
      expect(input).toHaveAttribute("min", isoDay(now, timezone));
      expect(input).toHaveAttribute("max", isoDay(now, timezone));
      expect(input).toHaveValue(isoDay(now, timezone));
      view.unmount();
    }
  });

  it("reconstructs a period, follows the job and opens the result, which says it was never the playlist", async () => {
    history.evolution.mockResolvedValue(evolution);
    history.snapshots.mockImplementation(async (_id: string, kind: string) => ({ items: kind === "reconstructed" && history.reconstruct.mock.calls.length > 0 ? [head()] : [], next_cursor: null }));
    history.reconstruct.mockResolvedValue({ job: job() });
    blends.jobs.mockResolvedValue({ items: [job({ status: "completed", result: { snapshot_id: "s1" } })] });
    history.snapshot.mockResolvedValue(view());
    const user = userEvent.setup();
    render(<TimeMachinePage blend={blendDetail()} />);
    const form = await screen.findByTestId("time-machine-reconstruct");
    expect(form).toHaveTextContent("Reconstructed from listening history, not a past playlist");
    await user.click(within(form).getByRole("radio", { name: "Shared favorites" }));
    await user.click(screen.getByTestId("time-machine-reconstruct-start"));
    await waitFor(() => expect(history.reconstruct).toHaveBeenCalledWith(expect.any(String), { period: "created", focus: "shared", limit: 50 }));
    const note = await screen.findByTestId("time-machine-reconstructed-note", {}, { timeout: 4000 });
    expect(note).toHaveTextContent("Reconstructed from listening history, not a past playlist");
    expect(note).toHaveTextContent("December 2026: Dec 1, 2026 to Dec 31, 2026.");
    expect(within(note).getByTestId("time-machine-coverage")).toHaveTextContent("The listening of 2 of 3 participants is in it. Their listening history covers all of that time for 1 person, part of it for 1 and none of it for 1.");
    const row = screen.getByTestId("time-machine-row");
    expect(within(row).getByText("Reconstructed")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: /Close/ })).toHaveAttribute("aria-expanded", "true");
  });

  it("says why viewers can't reconstruct", async () => {
    history.evolution.mockResolvedValue(evolution);
    history.snapshots.mockResolvedValue({ items: [], next_cursor: null });
    render(<TimeMachinePage blend={blendDetail({ role: "viewer", access: blendAccess(["view"]) })} />);
    expect(await screen.findByTestId("time-machine-reconstruct-blocked")).toHaveTextContent("Viewers listen along");
    expect(screen.queryByTestId("time-machine-reconstruct-start")).toBeNull();
  });

  it("marks a kept playlist as the real one, and after deleting it puts focus on the list", async () => {
    history.evolution.mockResolvedValue(evolution);
    let kept = [head({ id: "k1", kind: "saved", keep: true, title: "Our winter", period: null, coverage: null, current_from: "2026-12-20T10:00:00Z", current_to: "2027-01-02T10:00:00Z" })];
    history.snapshots.mockImplementation(async (_id: string, kind: string) => ({ items: kind === "saved" ? kept : [], next_cursor: null }));
    history.snapshot.mockResolvedValue(view());
    history.removeSnapshot.mockImplementation(async () => {
      kept = [];
    });
    const user = userEvent.setup();
    render(<TimeMachinePage blend={blendDetail()} />);
    const list = await screen.findByTestId("time-machine-saved");
    await within(list).findByText("Our winter");
    await user.click(within(list).getByRole("button", { name: /Open Our winter/ }));
    expect(await screen.findByTestId("time-machine-actual-note")).toHaveTextContent("This was the Blend’s playlist then.");
    expect(within(list).queryByText("Reconstructed")).toBeNull();
    await user.click(within(list).getByRole("button", { name: "Delete" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(history.removeSnapshot).toHaveBeenCalledWith(expect.any(String), "k1"));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Kept playlists" })).toHaveFocus());
  });
});

// --- evolution ---------------------------------------------------------------------------------------------------------

const evolutionData = (over: Partial<BlendEvolution> = {}): BlendEvolution => ({
  since: "2026-12-01",
  compatibility: {
    points: [
      { day: "2026-12-01", score: 50, pairs: 1, note: null },
      { day: "2026-12-15", score: 58, pairs: 1, note: "Cleo joined" },
      { day: "2027-01-30", score: 64, pairs: 3, note: null },
    ],
    yours: [{ person: ben, points: [{ day: "2027-01-30", score: 70 }] }],
    trend: "growing",
    change: 14,
    since: "2026-12-01",
    categories: [{ id: "artists", label: "Artists", before: 40, after: 55 }],
  },
  shared_artists: [{ id: "a", name: "Nina Simone", day: "2027-01-02", participants: 2, people: [you, ben] }],
  shared_genres: [],
  changes: [],
  recommendations: { items: [], hidden: 0 },
  milestones: [{ kind: "plays", value: 1000, day: "2027-01-20", text: "1,000 plays together" }],
  note: "This begins with the Blend. Nothing from before is guessed.",
  reconstruct: { focuses: [], note: "" },
  ...over,
});

describe("How it changed", () => {
  it("shows the score over time as a chart you can go through by keyboard, and as a table", async () => {
    history.evolution.mockResolvedValue(evolutionData());
    const user = userEvent.setup();
    render(<EvolutionPage blend={blendDetail()} />);
    expect(await screen.findByTestId("evolution-note")).toHaveTextContent("Nothing from before is guessed.");
    expect(screen.getByTestId("evolution-trend")).toHaveTextContent("since Dec 1, 2026");
    const plot = screen.getByTestId("score-chart-plot");
    expect(plot).toHaveAccessibleName(/3 points from Dec 1, 2026 to Jan 30, 2027, now 64 of 100/);
    plot.focus();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(screen.getByTestId("score-chart-tooltip")).toHaveTextContent("Cleo joined");
    const table = within(screen.getByTestId("evolution-chart")).getByRole("table", { hidden: true });
    expect(within(table).getAllByRole("row", { hidden: true })).toHaveLength(4);
    expect(table).toHaveTextContent("58 of 100");
    expect(screen.getByTestId("evolution-categories")).toHaveTextContent("Artists");
    expect(screen.getByTestId("evolution-artists")).toHaveTextContent("Nina Simone");
    expect(screen.getByTestId("evolution-milestones")).toHaveTextContent("1,000 plays together");
  });

  it("says when nothing has changed yet", async () => {
    history.evolution.mockResolvedValue(
      evolutionData({ compatibility: { points: [], yours: [], trend: null, change: null, since: null, categories: [] }, shared_artists: [], milestones: [] }),
    );
    render(<EvolutionPage blend={blendDetail()} />);
    expect(await screen.findByText("Nothing has changed yet")).toBeInTheDocument();
  });
});

// --- statistics ----------------------------------------------------------------------------------------------------------

const statistics = (over: Partial<BlendStatistics> = {}): BlendStatistics => ({
  period: { kind: "lifetime", key: "all", label: "All time", first_day: "2026-12-01", last_day: "2027-01-30", finished: false, tz: "UTC" },
  counted: { participants: 3, of: 4 },
  totals: { plays: 120, listened_ms: 7_200_000, recordings: 40, listeners: 3, added: 5, likes: 9, dislikes: 1 },
  most_played: { items: [{ ...blendItem(1), plays: 12, listeners: 2 }], hidden: 0 },
  artists: [{ id: "a", name: "Nina Simone", artwork_url: null, plays: 20, listeners: 2 }],
  genres: [{ id: "g", name: "Jazz", plays: 30, listeners: 3, share: 0.25 }],
  months: [
    { month: "2026-12", plays: 50, listened_ms: 3_000_000 },
    { month: "2027-01", plays: 70, listened_ms: 4_200_000 },
  ],
  people: [{ person: you, plays: 60, listened_ms: 3_600_000, playlist_share: 0.5, added: 3, votes: 4 }],
  others: { participants: 2, plays: 60, listened_ms: 3_600_000, playlist_share: 0.5, added: 2, votes: 5 },
  modules: [
    { module_id: "mix", module_name: "Mixer", key: "facts", label: "Fun facts", as_of: "2027-01-30T04:00:00Z", warning: null, cards: [{ label: "Longest night", value: "4 hours", detail: "On a Friday", person: null }] },
    { module_id: "gone", module_name: null, key: "x", label: "Other facts", as_of: null, warning: { code: "module_failed:x", message: "The extension didn’t answer." }, cards: [] },
  ],
  note: "Plays from Subsonic apps aren't included.",
  ...over,
});

describe("Statistics", () => {
  it("shows the numbers, people who aren't named added up, and cards from extensions with where they come from", async () => {
    history.statistics.mockResolvedValue(statistics());
    render(<StatisticsPage blend={blendDetail({ created_at: "2026-12-01T00:00:00Z" })} />);
    expect(await screen.findByTestId("statistics-counted")).toHaveTextContent("3 of 4 participants");
    expect(screen.getByTestId("statistics-others")).toHaveTextContent("2 other people");
    const modules = screen.getByTestId("statistics-modules");
    expect(modules).toHaveTextContent("from Mixer");
    expect(modules).toHaveTextContent("Longest night");
    expect(modules).toHaveTextContent("4 hours");
    expect(modules).toHaveTextContent("from a module that isn’t installed anymore");
    expect(modules).toHaveTextContent("The extension didn’t answer.");
    expect(within(screen.getByTestId("statistics-tracks")).getByRole("button", { name: "Play Most played" })).toBeInTheDocument();
    expect(history.statistics).toHaveBeenCalledWith(expect.any(String), "all");
  });

  it("asks again for another period", async () => {
    history.statistics.mockResolvedValue(statistics({ modules: undefined }));
    const user = userEvent.setup();
    render(<StatisticsPage blend={blendDetail({ created_at: "2026-12-01T00:00:00Z" })} />);
    await screen.findByTestId("statistics-body");
    expect(screen.queryByTestId("statistics-modules")).toBeNull();
    await user.click(screen.getByRole("combobox", { name: "Period" }));
    await user.click(await screen.findByRole("option", { name: "The last 30 days" }));
    await waitFor(() => expect(history.statistics).toHaveBeenCalledWith(expect.any(String), "30d"));
  });

  it("tells what the group does together without naming anybody, and says when too few people have a part", async () => {
    const few = { people: 1, reason: "too_few_people" as const };
    const group: BlendGroup = {
      needs: 3,
      genre_exploration: {
        people: 3,
        reason: null,
        genres: 9,
        known: 0.8,
        months: [
          { month: "2026-11", people: 2, genres: null, new_genres: null },
          { month: "2026-12", people: 3, genres: 5, new_genres: null },
          { month: "2027-01", people: 3, genres: 7, new_genres: 4 },
        ],
      },
      recording_preferences: { people: 3, reason: null, kinds: [{ id: "remix", name: "Remix", plays: 48, share: 0.4 }], others: { plays: 12, share: 0.1 }, known: 1 },
      playlist: { people: 3, reason: null, recordings: 40, played: 25, played_by_several: 9, average_share: 0.31 },
      discoveries: { people: 3, reason: null, recordings: 11, found: 12, kept: 5, found_by_several: 2, success_rate: null, needs_found: 20 },
      representation: few,
      milestones: [{ kind: "plays", value: 1000, day: "2027-01-12", text: "1,000 plays together" }],
    };
    history.statistics.mockResolvedValue(statistics({ group }));
    const { container } = render(<StatisticsPage blend={blendDetail({ created_at: "2026-12-01T00:00:00Z" })} />);
    const together = await screen.findByTestId("statistics-group");
    expect(within(together).getByTestId("group-genres")).toHaveTextContent("You played 9 genres from this Blend, 4 of them for the first time in it.");
    expect(within(together).getByTestId("group-genres")).toHaveTextContent("Months in which fewer than 3 people played something are left out.");
    expect(within(together).getByTestId("group-recordings")).toHaveTextContent("Remix40% of the plays");
    expect(within(together).getByTestId("group-discoveries")).toHaveTextContent("It takes 20 first plays to say a share.");
    expect(within(together).getByTestId("group-balance")).toHaveTextContent("One person has a part in this, and it takes 3.");
    expect(within(together).getByTestId("group-milestones")).toHaveTextContent("1,000 plays together");
    await expectAccessible(container);
  });

  it("says once when nothing can be said about the group", async () => {
    const few = { people: 2, reason: "too_few_people" as const };
    const group: BlendGroup = { needs: 3, genre_exploration: few, recording_preferences: few, playlist: few, discoveries: few, representation: few, milestones: [] };
    history.statistics.mockResolvedValue(statistics({ group }));
    render(<StatisticsPage blend={blendDetail({ created_at: "2026-12-01T00:00:00Z" })} />);
    expect(await screen.findByTestId("group-too-few")).toHaveTextContent("Fewer than 3 people");
    expect(screen.queryByTestId("group-genres")).toBeNull();
  });
});

// --- influence -----------------------------------------------------------------------------------------------------------

describe("Influence", () => {
  it("keeps what is confirmed apart from what may have come from here", async () => {
    const item = (id: string, certainty: "confirmed" | "inferred", text: string) => ({
      id,
      kind: certainty === "confirmed" ? ("liked" as const) : ("later_play" as const),
      certainty,
      day: "2027-01-10",
      listener: ben,
      introducers: [you],
      subject: { type: "recording" as const, recording: blendItem(1) },
      evidence: {},
      text,
    });
    const data: Influence = {
      confirmed: { items: [item("c1", "confirmed", "Ben liked a track you brought in.")], hidden: 0, next_cursor: "next" },
      inferred: { items: [item("i1", "inferred", "Ben played it more afterwards.")], hidden: 0, next_cursor: null },
      contributions: { people: [{ person: you, confirmed: 1, inferred: 1 }], others: null },
    };
    history.influence.mockResolvedValue(data);
    history.influencePage.mockResolvedValue({ items: [item("c2", "confirmed", "Ben made it a favorite.")], hidden: 0, next_cursor: null });
    const user = userEvent.setup();
    render(<InfluencePage blend={blendDetail()} />);
    const confirmed = await screen.findByTestId("influence-confirmed");
    const inferred = screen.getByTestId("influence-inferred");
    expect(confirmed).toHaveTextContent("Ben liked a track you brought in.");
    expect(confirmed).not.toHaveTextContent("Ben played it more afterwards.");
    expect(inferred).toHaveTextContent("Ben played it more afterwards.");
    expect(inferred).toHaveTextContent("Nobody said so.");
    await user.click(within(confirmed).getByRole("button", { name: /more/i }));
    expect(await within(confirmed).findByText("Ben made it a favorite.")).toBeInTheDocument();
    expect(history.influencePage).toHaveBeenCalledWith(expect.any(String), "confirmed", "next");
  });
});

// --- Blend Rewind --------------------------------------------------------------------------------------------------------

const recap = (over: Partial<BlendRecap> = {}): BlendRecap => ({
  id: "r1",
  version: 1,
  kind: "month",
  period: { key: "2027-01", label: "January 2027", start: null, end: null, first_day: "2027-01-01", last_day: "2027-01-31", days: 31, tz: "UTC" },
  totals: { listening_ms: 7_200_000, plays: 120, tracks: 40 },
  counted: { participants: 3, of: 4 },
  available: true,
  reason: null,
  cards: [
    { type: "listening_time", minutes: 120, hours: 2, previous_minutes: null },
    { type: "top_genre", genre: "Jazz", share: 0.4, others: [{ genre: "Soul", share: 0.2 }] },
    { type: "blend_compatibility", before: 50, after: 64, change: 14, first_day: "2027-01-01", last_day: "2027-01-31" },
    { type: "blend_contributions", people: [{ person: you, tracks: 10, added: 2, introduced: 1 }], others: { participants: 2, tracks: 8, added: 1, introduced: 0 } },
  ],
  personality: null,
  hidden: 0,
  finalized: true,
  generated_at: "2027-02-01T05:00:00Z",
  note: "Only plays from this Blend count.",
  ...over,
});

describe("Blend Rewind", () => {
  it("says how many participants are counted and shows its cards, never an anonymous id", async () => {
    history.recap.mockResolvedValue({ recap: recap(), job: null });
    const { container } = render(<RecapView blend={blendDetail()} kind="month" period="2027-01" />);
    expect(await screen.findByTestId("blend-recap-counted")).toHaveTextContent("3 of 4 participants are counted.");
    expect(screen.getByRole("heading", { name: "January 2027" })).toBeInTheDocument();
    const cards = screen.getAllByTestId("blend-recap-card");
    expect(cards).toHaveLength(4);
    expect(cards[1]).toHaveTextContent("Jazz");
    expect(cards[3]).toHaveTextContent("2 other people");
    expect(container.innerHTML).not.toContain(ANON);
  });

  it("shows that it's being made while its job runs", async () => {
    history.recap.mockResolvedValue({ recap: null, job: job({ kind: "recap", label: "Making a Blend Rewind", status: "running" }) });
    render(<RecapView blend={blendDetail()} kind="year" period="2026" />);
    expect(await screen.findByText(/Making this Blend Rewind/)).toBeInTheDocument();
  });

  it("says when there wasn't enough", async () => {
    history.recap.mockResolvedValue({ recap: recap({ available: false, reason: "Only one person listened.", cards: [] }), job: null });
    render(<RecapView blend={blendDetail()} kind="month" period="2027-01" />);
    expect(await screen.findByText("Only one person listened.")).toBeInTheDocument();
  });
});
