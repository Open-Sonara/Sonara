import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Milestone } from "@/lib/timemachine/milestones";
import type { PlaylistVersion, VersionsPage } from "@/lib/timemachine/playlists";
import type { HistoricalReport } from "@/lib/timemachine/rewind";
import { tmItem, tmReference } from "../shared/test-fixtures";

let permissions: string[] = ["library.stream", "playlists.create", "vault.use"];
let built = new Set<string>(["artists", "playlists", "rewind", "firstListens"]);

const { tm, playlists, library, rewind, milestones, revisions, toast, nav } = vi.hoisted(() => ({
  nav: { search: new URLSearchParams() },
  tm: { periods: vi.fn(), resolve: vi.fn(), job: vi.fn() },
  playlists: { list: vi.fn(), versions: vi.fn(), versionItems: vi.fn(), at: vi.fn(), removed: vi.fn(), saveVersion: vi.fn() },
  library: { points: vi.fn(), open: vi.fn(), contents: vi.fn(), detail: vi.fn(), playlist: vi.fn(), around: vi.fn() },
  rewind: { generate: vi.fn(), save: vi.fn(), list: vi.fn(), get: vi.fn(), remove: vi.fn() },
  milestones: { list: vi.fn(), firstListens: vi.fn() },
  revisions: { compare: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine", useSearchParams: () => nav.search }));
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
vi.mock("@/lib/timemachine/playlists", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/playlists")>();
  return { ...actual, historicalPlaylistsApi: playlists };
});
vi.mock("@/lib/timemachine/library", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/library")>();
  return { ...actual, historicalLibraryApi: library };
});
vi.mock("@/lib/timemachine/rewind", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/rewind")>();
  return { ...actual, historicalRewindApi: rewind };
});
vi.mock("@/lib/timemachine/milestones", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/milestones")>();
  return { ...actual, milestonesApi: milestones };
});
vi.mock("@/lib/vault/revisions", async (original) => {
  const actual = await original<typeof import("@/lib/vault/revisions")>();
  return { ...actual, revisionsApi: { ...actual.revisionsApi, ...revisions } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["library.stream", "playlists.create", "vault.use"];
  built = new Set(["artists", "playlists", "rewind", "firstListens"]);
  for (const group of [tm, playlists, library, rewind, milestones, revisions, toast]) for (const fn of Object.values(group)) fn.mockReset();
  tm.periods.mockResolvedValue({ years: [], months: [], presets: [], extra: {} });
  tm.resolve.mockResolvedValue({ items: [] });
  nav.search = new URLSearchParams();
});

const head = { id: "p1", name: "Mix", smart: false, deleted: false, kind: "normal", created_at: "2026-01-01T00:00:00Z", entries: 3, deleted_at: null, bin_entry_id: null, restorable: null, expires_at: null };
const version = (over: Partial<PlaylistVersion>): PlaylistVersion => ({ id: "r1", kind: "revision", number: 1, name: "Mix", entries: 2, valid_from: null, valid_until: "2026-06-09T10:00:00Z", from_known: false, source: "user", summary: "2 added", significant: false, ...over });

describe("Historical playlists", () => {
  it("shows an earlier version on the slider, plays it, saves it through the version route and links Vault's restore", async () => {
    const { PlaylistHistory } = await import("../playlists/playlist-history-page");
    const versions: VersionsPage = {
      playlist: head,
      versions: [version({ id: null, kind: "current", number: null, entries: 3, valid_from: "2026-06-09T10:00:00Z", valid_until: null }), version({})],
      count: 1,
      warnings: [{ code: "revisions_start_1_12", message: "x" }],
      notes: ["Edits made within 10 minutes of each other are kept as one version."],
    };
    playlists.versions.mockResolvedValue(versions);
    playlists.versionItems.mockResolvedValue({ playlist: head, version: version({}), rules_only: false, rules: null, items: [tmItem(0), tmReference(1, "deleted")], total: 2, hidden: 0, references: 1, warnings: [], notes: ["Sonara doesn't know when this version began: it is the earliest one kept."] });
    playlists.saveVersion.mockResolvedValue({ playlist_id: "new", name: "Mix (as of 9 June 2026)", entries: 2, slots: 1, hidden: 0, skipped: 0 });
    wrap(<PlaylistHistory playlistId="p1" />);
    expect(await screen.findByRole("heading", { name: "Earlier versions of Mix" })).toBeInTheDocument();
    const slider = screen.getByRole("slider");
    expect(slider).toHaveAttribute("aria-valuetext", expect.stringMatching(/^Version 1 of 2: Until .*, 2 entries$/));
    const view = await screen.findByTestId("timemachine-playlist-version");
    expect(view).toHaveTextContent("when it began isn’t known");
    expect(view).toHaveTextContent("2 entries, 1 recording that can’t be played now");
    expect(playlists.versionItems).toHaveBeenCalledWith("p1", "r1", 0);
    expect(screen.getByTestId("timemachine-playlist-restore-link")).toHaveAttribute("href", "/vault/revisions?entity_type=playlist&entity_id=p1");
    await userEvent.click(within(view).getByTestId("timemachine-save-playlist"));
    await userEvent.click(screen.getByTestId("timemachine-save-submit"));
    await waitFor(() => expect(playlists.saveVersion).toHaveBeenCalledWith("p1", "r1", expect.stringContaining("Mix (as of")));
  });

  it("shows a date's version or says the playlist wasn't there yet", async () => {
    const { PlaylistHistory } = await import("../playlists/playlist-history-page");
    playlists.versions.mockResolvedValue({ playlist: head, versions: [version({ id: null, kind: "current", number: null })], count: 0, warnings: [], notes: [] });
    playlists.at.mockImplementation(async (_id: string, when: { date?: string }) =>
      when.date ? { playlist: head, instant: "x", exists: false, reason: "not_created", version: null, certain: true, items: [], total: 0, hidden: 0, references: 0, warnings: [], notes: [] } : { playlist: head, instant: "x", exists: true, reason: null, version: null, certain: true, rules_only: false, items: [tmItem(0)], total: 1, hidden: 0, references: 0, warnings: [], notes: [] },
    );
    wrap(<PlaylistHistory playlistId="p1" />);
    expect(await screen.findByText(/No earlier versions are kept yet/)).toBeInTheDocument();
    const input = screen.getByTestId("timemachine-playlist-date");
    await userEvent.type(input, "2020-01-01");
    await userEvent.click(screen.getByTestId("timemachine-playlist-date-show"));
    expect(await screen.findByText("This playlist hadn’t been made yet then.")).toBeInTheDocument();
  });

  it("needs vault.use", async () => {
    const { HistoricalPlaylists } = await import("../playlists/playlists-page");
    permissions = ["library.stream"];
    wrap(<HistoricalPlaylists />);
    expect(screen.getByText("Historical playlists isn’t available for your account")).toBeInTheDocument();
    expect(playlists.list).not.toHaveBeenCalled();
  });
});

describe("Historical library", () => {
  it("shows the approximation with the API's words, and recovery points only with vault.use", async () => {
    const { HistoricalLibrary } = await import("../library/library-page");
    permissions = ["library.stream"];
    library.around.mockResolvedValue({ date: "2025-12-13", instant: "x", approximate: true, label: "Approximate: based on when files were added to Sonara.", counts: { tracks: 2, albums: 1, artists: 1, added_in_previous_30_days: 1, added_since: 5 }, items: [tmItem(0), tmReference(1, "deleted")], next_cursor: null, nearest_point: null, warnings: [] });
    wrap(<HistoricalLibrary />);
    expect(await screen.findByText("Approximate: based on when files were added to Sonara.")).toBeInTheDocument();
    expect(screen.queryByTestId("timemachine-library-points")).toBeNull();
    expect(library.points).not.toHaveBeenCalled();
  });

  it("opens a recovery point only when asked", async () => {
    const { HistoricalLibrary } = await import("../library/library-page");
    const point = { id: "pt", created_at: "2026-03-01T00:00:00Z", kind: "complete", has_catalog: true, explorable: true, opened: false, preparing: false, job_id: null };
    library.around.mockResolvedValue({ date: "2025-12-13", instant: "x", approximate: true, label: "Approximate.", counts: { tracks: 0, albums: 0, artists: 0, added_in_previous_30_days: 0, added_since: 0 }, items: [], next_cursor: null, nearest_point: null, warnings: [] });
    library.points.mockResolvedValue({ items: [point], next_cursor: null, warnings: [] });
    library.contents.mockResolvedValue({ state: "not_opened", point, job_id: null, message: "Open this recovery point to see what your library held then." });
    library.open.mockResolvedValue({ state: "preparing", point, job_id: "j", message: "Being read." });
    wrap(<HistoricalLibrary />);
    await userEvent.click(await screen.findByRole("button", { name: "Look at it" }));
    expect(await screen.findByText("Open this recovery point to see what your library held then.")).toBeInTheDocument();
    expect(library.open).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("timemachine-library-open"));
    await waitFor(() => expect(library.open).toHaveBeenCalledWith("pt"));
  });
});

const milestone = (over: Partial<Milestone>): Milestone => ({ id: "m1", kind: "plays_100", title: "100th play", label: "100th play", subject_kind: "track", subject_id: "t0", day: "2019-05-03", occurred_at: "2019-05-03T10:00:00Z", precision: "second", first_known: false, source_key: "native", imported: true, evidence: {}, item: tmItem(0), notified_at: null, ...over });

describe("First known listens", () => {
  it("lists milestones by year with their source", async () => {
    const { FirstListensPage } = await import("../milestones/first-listens-page");
    milestones.list.mockResolvedValue({ items: [milestone({}), milestone({ id: "m2", kind: "top_day", title: "Your busiest listening day", label: null, day: "2020-02-02", evidence: { plays: 87 }, item: null, imported: false })], total: 2, hidden: 0, offset: 0, limit: 100, computed_at: null, pending: false, job_id: null, period: null, warnings: [] });
    milestones.firstListens.mockResolvedValue({ kind: "tracks", period: { label: "2026" }, first_known: true, items: [], total: 0, hidden: 0, offset: 0, limit: 100, unmatched: 0 });
    wrap(<FirstListensPage />);
    const entries = await screen.findAllByTestId("timemachine-milestone");
    expect(entries[0]).toHaveTextContent("100th play");
    expect(entries[0]).toHaveTextContent("Includes imported listening history");
    expect(entries[1]).toHaveTextContent("87 plays that day");
    expect(screen.getByRole("heading", { name: "2019" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "2020" })).toBeInTheDocument();
  });
});

const report = (over: Partial<HistoricalReport> = {}): HistoricalReport =>
  ({
    version: 1,
    kind: "custom",
    period: { key: "custom", start: null, end: null, first_day: "2019-01-01", last_day: "2019-12-31", days: 365, tz: "UTC" },
    totals: { listening_ms: 600_000, plays: 10, completed: 10, skips: 0, tracks: 3, artists: 2, albums: 2, active_days: 4 },
    available: true,
    cards: [{ type: "milestones", title: "Milestones", items: [milestone({})], first_artists: 2, first_genres: 0, note: "Milestones are based on the listening history Sonara knows about." }],
    personality: null,
    finalized: true,
    generated_at: "2026-12-13T00:00:00Z",
    saved: false,
    historical: {
      period: { spec: "year:2019", kind: "year", start_day: "2019-01-01", end_day: "2019-12-31", days: 365, label: "2019", precision: "day", partial: false, partial_reasons: [], subject_id: null },
      title: "Rewind 2019",
      tz: "UTC",
      coverage: { state: "partial", warnings: [], counts: {}, covered_days: 200, days: 365 },
      sources: [{ key: "native", kind: "native", name: "Played in Sonara", plays: 10 }],
    },
    ...over,
  }) as unknown as HistoricalReport;

describe("Historical Rewind", () => {
  it("builds a Rewind for a period, shows coverage, sources and milestones, and saves it as a new report", async () => {
    const { HistoricalRewind } = await import("../rewind/historical-rewind-page");
    rewind.list.mockResolvedValue({ items: [], total: 0 });
    rewind.generate.mockResolvedValue(report());
    rewind.save.mockResolvedValue({ ...report(), id: "s1", saved: true });
    wrap(<HistoricalRewind />);
    await waitFor(() => expect(screen.getByTestId("timemachine-rewind-generate")).toBeEnabled());
    await userEvent.click(screen.getByTestId("timemachine-rewind-generate"));
    expect(await screen.findByRole("heading", { name: "Rewind 2019" })).toBeInTheDocument();
    expect(screen.getByText("Where the plays came from: Sonara: 10 plays.")).toBeInTheDocument();
    expect(screen.getByTestId("rewind-milestones")).toHaveTextContent("100th play");
    expect(screen.getByTestId("rewind-milestones")).toHaveTextContent("2 artists first listened to.");
    expect(screen.getByTestId("timemachine-rewind-own")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("timemachine-rewind-save"));
    await waitFor(() => expect(rewind.save).toHaveBeenCalledWith({ period: expect.stringMatching(/^year:\d{4}$/), label: "Rewind 2019", job_id: undefined }));
  });

  it("starts from the period a Timeline link names", async () => {
    const { HistoricalRewind } = await import("../rewind/historical-rewind-page");
    nav.search = new URLSearchParams("period=month:2019-03");
    rewind.list.mockResolvedValue({ items: [], total: 0 });
    rewind.generate.mockResolvedValue(report());
    wrap(<HistoricalRewind />);
    await waitFor(() => expect(screen.getByTestId("timemachine-rewind-generate")).toBeEnabled());
    await userEvent.click(screen.getByTestId("timemachine-rewind-generate"));
    await waitFor(() => expect(rewind.generate).toHaveBeenCalledWith("month:2019-03"));
  });

  it("waits for a long period's job and saves from it", async () => {
    const { HistoricalRewind } = await import("../rewind/historical-rewind-page");
    tm.job.mockResolvedValue({ id: "j1", kind: "rewind", status: "completed", result: { report: report() } });
    rewind.list.mockResolvedValue({ items: [], total: 0 });
    rewind.generate.mockResolvedValue({ job: { id: "j1", status: "queued" } });
    rewind.save.mockResolvedValue({ ...report(), id: "s1", saved: true });
    wrap(<HistoricalRewind />);
    await waitFor(() => expect(screen.getByTestId("timemachine-rewind-generate")).toBeEnabled());
    await userEvent.click(screen.getByTestId("timemachine-rewind-generate"));
    expect(await screen.findByRole("heading", { name: "Rewind 2019" })).toBeInTheDocument();
    expect(tm.job).toHaveBeenCalledWith("j1");
    await userEvent.click(screen.getByTestId("timemachine-rewind-save"));
    await waitFor(() => expect(rewind.save).toHaveBeenCalledWith(expect.objectContaining({ job_id: "j1" })));
  });

  it("generates a saved report again and replaces it only after confirming", async () => {
    const { SavedRewind } = await import("../rewind/saved-rewind-page");
    rewind.get.mockResolvedValue(report({ id: "s1", label: "My 2019", saved: true, created_at: "2026-01-01T00:00:00Z" }));
    rewind.generate.mockResolvedValue(report({ totals: { listening_ms: 1_200_000, plays: 15, completed: 15, skips: 0, tracks: 4, artists: 2, albums: 2, active_days: 5 } }));
    rewind.save.mockResolvedValue(report({ id: "s1", saved: true }));
    wrap(<SavedRewind id="s1" />);
    expect(await screen.findByRole("heading", { name: "My 2019" })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("timemachine-rewind-regenerate"));
    await waitFor(() => expect(rewind.generate).toHaveBeenCalledWith("year:2019"));
    const comparison = await screen.findByTestId("timemachine-rewind-regenerated");
    expect(within(comparison).getByRole("row", { name: /Plays 10 15 \+5/ })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("timemachine-rewind-replace"));
    expect(rewind.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Replace" }));
    await waitFor(() => expect(rewind.save).toHaveBeenCalledWith({ period: "year:2019", label: "My 2019", job_id: undefined, replace_id: "s1", confirm_replace: true }));
  });
});

describe("Links and cards on other pages", () => {
  it("shows Rewind's milestones card with links to what each milestone names", async () => {
    const { MilestonesCard } = await import("../rewind/milestones-card");
    const items = [milestone({ subject_id: null }), milestone({ id: "m2", kind: "first_artist", title: "First known listen of an artist", label: "Björk", subject_kind: "artist", subject_id: "a1", artist_id: "a1", precision: "day", occurred_at: null, item: null })];
    const { unmount } = wrap(<MilestonesCard report={{ cards: [{ type: "milestones", title: "Milestones", items, first_artists: 1, first_genres: 0, note: "Milestones are based on the listening history Sonara knows about." }] as never }} />);
    const card = screen.getByTestId("rewind-milestones");
    expect(card).toHaveTextContent("100th play");
    expect(within(card).getByRole("link", { name: "First known listen of an artist: Björk" })).toHaveAttribute("href", expect.stringMatching(/\/artists\/a1$/));
    expect(card).toHaveTextContent("1 artist first listened to.");
    unmount();
    wrap(<MilestonesCard report={{ cards: [] }} />);
    expect(screen.queryByTestId("rewind-milestones")).toBeNull();
  });

  it("links Rewind and playlists to Time Machine once those pages are built", async () => {
    const { HistoricalRewindLink } = await import("../rewind/historical-rewind-link");
    const { EarlierVersionsLink } = await import("../playlists/earlier-versions-link");
    const first = wrap(
      <>
        <HistoricalRewindLink />
        <EarlierVersionsLink playlistId="p1" />
      </>,
    );
    expect(screen.getByTestId("rewind-historical-link")).toHaveAttribute("href", "/time-machine/rewind");
    expect(screen.getByTestId("playlist-earlier-versions")).toHaveAttribute("href", "/time-machine/playlists/p1");
    first.unmount();
    built = new Set();
    wrap(
      <>
        <HistoricalRewindLink />
        <EarlierVersionsLink playlistId="p1" />
      </>,
    );
    expect(screen.queryByTestId("rewind-historical-link")).toBeNull();
    expect(screen.queryByTestId("playlist-earlier-versions")).toBeNull();
  });
});
