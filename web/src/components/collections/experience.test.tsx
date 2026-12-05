import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import type { CellState, MatrixPage, MatrixRow, Overview, VideoSummary } from "@/lib/collections/experience";
import type { Collection } from "@/lib/collections/types";
import { CollectionCleanupDialog } from "./collection-cleanup-dialog";
import { CollectionDetail } from "./collection-detail";
import { CollectionListen } from "./collection-listen";
import { CollectionMatrix, MatrixGrid } from "./collection-matrix";
import { CollectionShareDialog } from "./collection-share-dialog";
import { CollectionsOverview } from "./collections-overview";
import { MissingVideos } from "./missing-videos";
import { RewindCollectionInsights } from "./rewind-insights";

const push = vi.fn();
let permissions = ["collections.use", "library.view", "library.stream"];
const api = {
  overview: vi.fn(),
  setWidgets: vi.fn(),
  listen: vi.fn(),
  matrix: vi.fn(),
  shares: vi.fn(),
  setShares: vi.fn(),
  cleanupPreview: vi.fn(),
  cleanup: vi.fn(),
  job: vi.fn(),
  videos: vi.fn(),
  videoSummary: vi.fn(),
  downloadVideo: vi.fn(),
  get: vi.fn(),
  jobs: vi.fn(),
  history: vi.fn(),
  profiles: vi.fn(),
  addItem: vi.fn(),
  pin: vi.fn(),
  unpin: vi.fn(),
};

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/collections", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/components/flow/run-menu", () => ({ FlowRunItems: () => null }));
vi.mock("@/components/storage/storage-menu", () => ({ StorageMenuItems: () => null }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", display_name: "Me", permissions }) }));
vi.mock("@/lib/library/use-likes", () => ({ useFavoriteIds: () => ({ data: new Set() }), useToggleFavorite: () => ({ mutate: vi.fn() }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return {
    ...actual,
    workspaceApi: { ...actual.workspaceApi, addItem: (k: string) => api.addItem(k), pin: (k: string) => api.pin(k), unpin: (k: string) => api.unpin(k) },
    rolesApi: { list: vi.fn().mockResolvedValue({ items: [] }) },
    playlistsApi: { ...actual.playlistsApi, people: vi.fn().mockResolvedValue({ items: [] }) },
  };
});
vi.mock("@/lib/collections/api", async (original) => {
  const actual = await original<typeof import("@/lib/collections/api")>();
  return { ...actual, collectionsApi: { ...actual.collectionsApi, job: (id: string) => api.job(id), get: (id: string) => api.get(id), jobs: (id: string) => api.jobs(id) } };
});
vi.mock("@/lib/collections/experience", async (original) => {
  const actual = await original<typeof import("@/lib/collections/experience")>();
  return {
    ...actual,
    experienceApi: {
      ...actual.experienceApi,
      overview: () => api.overview(),
      setWidgets: (b: unknown) => api.setWidgets(b),
      listen: (id: string, mode: string) => api.listen(id, mode),
      matrix: (id: string, params: unknown) => api.matrix(id, params),
      shares: (id: string) => api.shares(id),
      setShares: (id: string, s: unknown) => api.setShares(id, s),
      cleanupPreview: (id: string) => api.cleanupPreview(id),
      cleanup: (id: string, job: string, ids: string[]) => api.cleanup(id, job, ids),
      videos: (params: unknown) => api.videos(params),
      videoSummary: (params: unknown) => api.videoSummary(params),
      downloadVideo: (id: string) => api.downloadVideo(id),
      history: (id: string, params: unknown) => api.history(id, params),
      profiles: () => api.profiles(),
    },
  };
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

function collection(over: Partial<Collection> = {}): Collection {
  return {
    id: ID, kind: "recording_set", name: "Road trip", description: null, scope: "personal", owner_id: "me", owner_name: "Me", access: "owner",
    state: "active", state_changed_at: null, definition: {}, artist_id: null, album_id: null, release_group_id: null, edition_id: null,
    profile_id: null, monitoring: "disabled", acquisition_mode: "disabled", artwork_id: null, artwork_url: null, origin: "user", needs_review: false,
    stats: {
      eligible: 3, satisfied: 2, owned: 2, playable: 1, quality_ok: 2, replicated: 0, unverified: 0, missing: 1, excluded: 0, completion: 66.67, provisional: false, computed_at: null,
      extra: { quality: { applicable: 2, preferred: 2, acceptable: 0, temporary: 0, below_quality: 0, not_assessable: 0, not_applicable: 0 }, quality_profile: { applicable: true, id: "qp", name: "Flexible Audiophile", source: "official", legacy: null } },
    },
    refreshed_at: null, created_at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z", ...over,
  };
}

function overview(over: Partial<Overview> = {}): Overview {
  return {
    counts: { collections: 4, monitored_artists: 2, monitored_releases: 1, complete_albums: 10, incomplete_albums: 3, provisional_albums: 0, restricted: false, missing_recordings: null, missing_originals: 5, missing_videos: 7, pending_acquisitions: 1, awaiting_review: null, temporarily_unavailable: 2, temporarily_unavailable_sources: null, collection_jobs: 0 },
    scopes: {}, recently_completed: [{ id: ID, name: "Blue", kind: "release", completed_at: "2026-12-01T10:00:00Z", eligible: 12, satisfied: 12 }],
    recently_discovered: [], active_jobs: [], milestones: [{ code: "first_completed_album", title: "First album completed", description: "", achieved_at: "2026-12-01T10:00:00Z", collection_id: ID, name: "Blue", details: {}, ongoing: false }],
    widgets: { widgets: ["counters", "recently_completed", "recently_discovered", "active_jobs", "milestones"], hidden: [] }, pinned: false, generated_at: "2026-12-04T10:00:00Z", ...over,
  };
}

const STATES: CellState[] = ["owned", "missing", "awaiting_acquisition", "review", "excluded", "temporarily_unavailable", "below_quality", "upgrade_available"];

function row(n: number, cells: number): MatrixRow {
  return {
    id: `edition:${n}`, edition_id: `e${n}`, title: `Release ${n}`, artist: "Band", edition_label: null, release_date: `${2000 + (n % 20)}`, release_types: ["album"],
    album_id: n === 0 ? "album-0" : null, release_group_id: null, catalog_state: "complete", requirements: cells, eligible: cells, owned: 1, excluded: 0, complete: false, completion: 10, truncated: false,
    cells: Array.from({ length: cells }, (_, c) => ({ requirement_id: `r${n}-${c}`, label: String(c + 1), disc: 1, position: c + 1, title: `Song ${n}.${c + 1}`, artist: null, state: STATES[(n + c) % STATES.length], state_label: "", satisfaction: "missing", requirement_state: "eligible", exclusion_reason: null, playable: null, track_id: null, missing_recording_id: null, missing_status: null, length_ms: 185_000, kind: "edition_track" })),
  };
}

function page(rows: MatrixRow[], over: Partial<MatrixPage> = {}): MatrixPage {
  return { rows, next_cursor: null, total_rows: rows.length, columns: Math.max(0, ...rows.map((r) => r.cells.length)), release_types: ["album", "live"], states: {}, statuses: ["complete", "incomplete"], ...over };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const original = window.matchMedia;
function phone(on: boolean) {
  window.matchMedia = ((query: string) => ({ matches: on && query === "(max-width: 767px)", media: query, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false })) as unknown as typeof window.matchMedia;
}

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

/** jsdom lays nothing out: give scroll containers a size so the virtualizer has a viewport. */
function sized(width = 600, height = 300) {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(width);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(height);
}

beforeEach(() => {
  permissions = ["collections.use", "library.view", "library.stream"];
  phone(false);
});
afterEach(() => {
  window.matchMedia = original;
});

describe("Collections overview", () => {
  it("shows the counters with their scope, says what isn't available, and saves widgets", async () => {
    api.overview.mockResolvedValue(overview());
    api.setWidgets.mockResolvedValue({});
    wrap(<CollectionsOverview />);
    expect(await screen.findByTestId("counter-collections")).toHaveTextContent("4");
    expect(screen.getByTestId("counter-missing_recordings")).toHaveTextContent("—");
    const originals = screen.getByTestId("counter-missing_originals").closest("a");
    expect(originals).toHaveAttribute("href", "/library/missing-originals");
    expect(within(originals!).getByText("Whole library")).toBeInTheDocument();
    // counters link to their page: monitored artists and releases are in the Watch center (Phase 37)
    expect(screen.getByTestId("counter-monitored_artists").closest("a")).toHaveAttribute("href", "/watch/artists");
    expect(screen.getByTestId("counter-monitored_releases").closest("a")).toHaveAttribute("href", "/watch/releases");
    expect(screen.getByTestId("milestone-first_completed_album")).toHaveTextContent("First album completed");
    const user = userEvent.setup();
    await user.click(screen.getByTestId("collections-customize"));
    const dialog = await screen.findByTestId("widgets-dialog");
    await user.click(within(dialog).getByLabelText("Milestones"));
    await user.click(within(dialog).getByRole("button", { name: "Move Recently completed up" }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.setWidgets).toHaveBeenCalledWith({ widgets: ["recently_completed", "counters", "recently_discovered", "active_jobs", "milestones"], hidden: ["milestones"] }),
    );
  });

  it("hides widgets people turned off and pins the center to the sidebar", async () => {
    api.overview.mockResolvedValue(overview({ widgets: { widgets: ["counters", "recently_completed", "recently_discovered", "active_jobs", "milestones"], hidden: ["milestones", "counters"] } }));
    api.addItem.mockResolvedValue(undefined);
    api.pin.mockResolvedValue(undefined);
    wrap(<CollectionsOverview />);
    expect(await screen.findByTestId("widget-recently_completed")).toBeInTheDocument();
    expect(screen.queryByTestId("widget-milestones")).not.toBeInTheDocument();
    expect(screen.queryByTestId("collections-counters")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Pin to sidebar" }));
    await waitFor(() => expect(api.pin).toHaveBeenCalledWith("page:collections"));
    expect(api.addItem).toHaveBeenCalledWith("page:collections");
  });
});

describe("Collection matrix", () => {
  it("virtualizes rows and columns and names every cell's state in words", async () => {
    sized();
    const rows = Array.from({ length: 60 }, (_, n) => row(n, 40));
    render(<MatrixGrid rows={rows} columns={40} onInspect={vi.fn()} />);
    const grid = screen.getByRole("grid", { name: "Releases and their recordings" });
    expect(grid).toHaveAttribute("aria-rowcount", "61");
    expect(grid).toHaveAttribute("aria-colcount", "41");
    const cells = within(grid).getAllByRole("gridcell");
    expect(cells.length).toBeGreaterThan(0);
    expect(cells.length).toBeLessThan(60 * 40); // only what's in view (and a little overscan) is rendered
    const first = within(grid).getByRole("button", { name: "1. Song 0.1: Owned and available" });
    expect(first).toHaveAttribute("tabindex", "0");
    expect(within(grid).getByRole("button", { name: "2. Song 0.2: Missing" })).toHaveAttribute("tabindex", "-1");
  });

  it("moves between cells with the arrow keys", async () => {
    sized();
    render(<MatrixGrid rows={[row(0, 5), row(1, 5)]} columns={5} onInspect={vi.fn()} />);
    const first = screen.getByRole("button", { name: /^1\. Song 0\.1:/ });
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowRight" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /^2\. Song 0\.2:/ })));
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /^2\. Song 1\.2:/ })));
    fireEvent.keyDown(document.activeElement!, { key: "Home" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /^1\. Song 1\.1:/ })));
  });

  it("filters, opens a cell's details and offers a list instead of the grid", async () => {
    api.matrix.mockResolvedValue(page([row(0, 3), row(1, 2)]));
    wrap(<CollectionMatrix id={ID} />);
    expect(await screen.findByTestId("collection-matrix-grid")).toBeInTheDocument();
    // Phase 36: below the quality wanted and a real upgrade are two states, each in words
    expect(within(screen.getByTestId("matrix-legend")).getByText("Below the quality wanted")).toBeInTheDocument();
    expect(within(screen.getByTestId("matrix-legend")).getByText("Upgrade available")).toBeInTheDocument();
    expect(api.matrix).toHaveBeenCalledWith(ID, expect.objectContaining({ limit: 20 }));
    const user = userEvent.setup();
    await user.click(screen.getByTestId("matrix-view-list"));
    const list = await screen.findByTestId("collection-matrix-list");
    await user.click(within(list).getByRole("button", { name: /Song 0\.2/ }));
    const dialog = await screen.findByTestId("matrix-cell-dialog");
    expect(within(dialog).getByText("Missing")).toBeInTheDocument();
    expect(within(dialog).getByText("3:05")).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Open the album" })).toHaveAttribute("href", "/albums/album-0");
    await user.keyboard("{Escape}");
    await user.click(screen.getByTestId("matrix-view-table"));
    const table = await screen.findByRole("table");
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Release", "Track", "Title", "State"]);
    expect(within(table).getByRole("rowheader", { name: /Release 0/ })).toHaveAttribute("rowspan", "3");
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 5);
  });

  it("starts as a list on a 360 px phone", async () => {
    phone(true);
    api.matrix.mockResolvedValue(page([row(0, 3)]));
    wrap(<CollectionMatrix id={ID} />);
    expect(await screen.findByTestId("collection-matrix-list")).toBeInTheDocument();
    expect(screen.queryByTestId("collection-matrix-grid")).not.toBeInTheDocument();
    for (const button of within(screen.getByTestId("collection-matrix-list")).getAllByRole("button")) expect(button.className).toContain("min-h-11");
  });
});

describe("Listening", () => {
  it("queues only what the server says can play, in the chosen mode", async () => {
    const tracks = [{ id: "t1", title: "One", artists: [], stream_url: "/s/t1" }, { id: "t2", title: "Two", artists: [], stream_url: "/s/t2" }] as unknown as ApiTrack[];
    api.listen.mockImplementation((_id: string, mode: string) =>
      Promise.resolve({ mode, label: mode, description: "", tracks: mode === "album_marathon" ? [] : tracks, total: mode === "album_marathon" ? 0 : 2, truncated: false, skipped_unavailable: 1, message: mode === "album_marathon" ? "No album in this collection is complete yet." : null, context: { type: "collection", id: ID, name: "Road trip" } }),
    );
    wrap(<CollectionListen collection={collection()} />);
    const summary = await screen.findByTestId("collection-listen-summary");
    await waitFor(() => expect(summary).toHaveTextContent("2 recordings to play. 1 can’t play right now and is left out."));
    expect(screen.getByTestId("collection-play")).toBeEnabled();
    expect(api.listen).toHaveBeenCalledWith(ID, "in_order");
  });
});

describe("Sharing", () => {
  it("lists shares, changes access and saves without touching music", async () => {
    api.shares.mockResolvedValue({ items: [{ user_id: "u1", role: null, access: "view", name: "Ivy", can_use: false }] });
    api.setShares.mockResolvedValue({ items: [{ user_id: "u1", role: null, access: "edit", name: "Ivy", can_use: true }] });
    const onOpenChange = vi.fn();
    wrap(<CollectionShareDialog collection={collection()} open onOpenChange={onOpenChange} />);
    const share = await screen.findByTestId("collection-share");
    expect(within(share).getByText("Ivy")).toBeInTheDocument();
    expect(within(share).getByText(/Can’t open it yet/)).toBeInTheDocument();
    expect(screen.getByText(/No music is copied/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(within(share).getByRole("combobox", { name: "What Ivy can do" }));
    await user.click(await screen.findByRole("option", { name: "Can edit" }));
    await user.click(screen.getByTestId("collection-share-save"));
    await waitFor(() => expect(api.setShares).toHaveBeenCalledWith(ID, [{ user_id: "u1", role: null, access: "edit", name: "Ivy", can_use: false }]));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });
});

describe("Media cleanup", () => {
  it("needs a preview and an explicit confirmation, and only offers unreferenced recordings", async () => {
    permissions = ["collections.use", "library.manage"];
    api.cleanupPreview.mockResolvedValue({ job: { id: "job1", state: "queued" } });
    api.job.mockResolvedValue({
      id: "job1", kind: "cleanup_preview", state: "ready", result: {
        total: 3, removable: 1, protected: 2, removable_bytes: 2048, counts: { playlists: 1, other_collections: 1 }, truncated: false, notice: "",
        items: [{ track_id: "t1", title: "Free", artist: "Band", reasons: [], removable: true, size_bytes: 2048 }, { track_id: "t2", title: "Kept", artist: null, reasons: ["playlists"], removable: false, size_bytes: 10 }],
      },
    });
    api.cleanup.mockResolvedValue({ moved: 1, files: 1, bytes: 2048, skipped: [], where: "", restorable: true });
    wrap(<CollectionCleanupDialog collection={collection()} open onOpenChange={vi.fn()} />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("cleanup-preview-start"));
    const preview = await screen.findByTestId("cleanup-preview");
    expect(within(preview).getByText("In a playlist: 1")).toBeInTheDocument();
    expect(within(preview).queryByText("Kept")).not.toBeInTheDocument();
    const confirm = screen.getByTestId("cleanup-confirm");
    expect(confirm).toBeDisabled();
    await user.click(within(preview).getByLabelText(/Free/));
    expect(confirm).toBeDisabled(); // still needs the confirmation box
    await user.click(within(preview).getByLabelText(/Move 1 recording/));
    await user.click(confirm);
    await waitFor(() => expect(api.cleanup).toHaveBeenCalledWith(ID, "job1", ["t1"]));
  });

  it("explains the permission instead of offering the move", async () => {
    api.cleanupPreview.mockResolvedValue({ job: { id: "job2", state: "queued" } });
    api.job.mockResolvedValue({ id: "job2", kind: "cleanup_preview", state: "ready", result: { total: 1, removable: 1, protected: 0, removable_bytes: 1, counts: {}, truncated: false, notice: "", items: [{ track_id: "t1", title: "Free", artist: null, reasons: [], removable: true, size_bytes: 1 }] } });
    wrap(<CollectionCleanupDialog collection={collection()} open onOpenChange={vi.fn()} />);
    await userEvent.setup().click(screen.getByTestId("cleanup-preview-start"));
    expect(await screen.findByText(/needs the “Manage the library” permission/)).toBeInTheDocument();
    expect(screen.queryByTestId("cleanup-confirm")).not.toBeInTheDocument();
  });
});

describe("Missing videos", () => {
  const summary: VideoSummary = {
    kinds: [], all_kinds: [], counts: { recordings: 4, with_video: 2, missing: 2, suggested: 1, no_local_copy: 1 }, percent: 50, auto_acquire: "requested",
    limits: { enabled: true, quota_bytes: 50 * 1024 ** 3, used_bytes: 1024 ** 3, downloaded_bytes: 1024 ** 2, collections_cap_bytes: 10 * 1024 ** 3 }, can_download: true,
  };
  const items = [
    { track_id: "t1", title: "Song", artist: "Band", album: null, album_id: null, state: "no_copy", suggested: 0, confirmed: [{ video_id: "v1", title: "Song", kind: "official", kind_label: "Official music video", status: "confirmed", source_kind: "youtube", official: true, local_copy: false }] },
    { track_id: "t2", title: "Other", artist: "Band", album: null, album_id: null, state: "suggested", suggested: 2, confirmed: [] },
  ];

  it("shows video completeness apart from audio, and downloads copies within the limits", async () => {
    permissions = ["collections.use", "acquisition.request"];
    api.videoSummary.mockResolvedValue(summary);
    api.videos.mockResolvedValue({ items, next_cursor: null });
    api.downloadVideo.mockResolvedValue({ job_id: "j", state: "queued", created: true });
    wrap(<MissingVideos />);
    expect(await screen.findByTestId("videos-percent")).toHaveTextContent("50 %");
    expect(screen.getByTestId("videos-summary")).toHaveTextContent(/separate from audio completeness/);
    const rows = await screen.findAllByTestId("video-row");
    expect(within(rows[1]).getByRole("link", { name: "Review 2 suggestions" })).toHaveAttribute("href", "/library/videos");
    await userEvent.setup().click(within(rows[0]).getByRole("button", { name: "Download the video of Song" }));
    await waitFor(() => expect(api.downloadVideo).toHaveBeenCalledWith("v1"));
  });

  it("offers no download to people who can't request acquisitions", async () => {
    api.videoSummary.mockResolvedValue(summary);
    api.videos.mockResolvedValue({ items, next_cursor: null });
    wrap(<MissingVideos />);
    const rows = await screen.findAllByTestId("video-row");
    expect(within(rows[0]).queryByRole("button", { name: /Download/ })).not.toBeInTheDocument();
  });
});

describe("Rewind collection insights", () => {
  it("shows what was collected apart from listening, and nothing for older reports", () => {
    const report = { collection_insights: [{ type: "collection_albums_completed", count: 2, examples: [{ name: "Blue" }] }, { type: "unknown_future_card" }] } as never;
    const { unmount } = render(<RewindCollectionInsights report={report} />);
    const section = screen.getByTestId("rewind-collection-insights");
    expect(within(section).getByText("2 albums")).toBeInTheDocument();
    expect(within(section).getByText(/not your listening/)).toBeInTheDocument();
    expect(within(section).getAllByRole("listitem")).toHaveLength(1);
    unmount();
    const { container } = render(<RewindCollectionInsights report={{} as never} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Collection page", () => {
  beforeEach(() => {
    api.jobs.mockResolvedValue({ items: [{ id: "j1", kind: "scan", collection_id: ID, state: "running", progress: 0.5, params: {}, result: {}, error: null, expires_at: null, created_at: "2026-12-04T10:00:00Z", started_at: null, finished_at: null }] });
    api.listen.mockResolvedValue({ mode: "in_order", label: "", description: "", tracks: [], total: 0, truncated: false, skipped_unavailable: 2, message: null, context: { type: "collection", id: ID, name: "Road trip" } });
    api.matrix.mockResolvedValue(page([]));
    api.history.mockResolvedValue({ items: [{ id: "h1", collection_id: ID, action: "created", label: "Collection created", verified: false, count: 1, details: {}, actor: { id: "me", name: "Me" }, created_at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z" }], next_cursor: null });
    api.profiles.mockRejectedValue(new Error("not built"));
  });

  it("shows the measures of §51.26 and offers sharing, cleanup and export to the owner", async () => {
    api.get.mockResolvedValue(collection());
    wrap(<CollectionDetail id={ID} />);
    expect(await screen.findByTestId("collection-title")).toHaveTextContent("Road trip");
    expect(screen.getByTestId("collection-fact-owned")).toHaveTextContent("2 of 3");
    expect(screen.getByTestId("collection-fact-playable-now")).toHaveTextContent("1 of 2");
    expect(screen.getByTestId("collection-fact-quality-compliance")).toHaveTextContent("2 of 2 at the preferred quality");
    expect(screen.getByTestId("collection-quality-profile")).toHaveTextContent("Flexible Audiophile");
    expect(screen.getByTestId("collection-fact-cloud-replication")).toHaveTextContent("0 of 2");
    await waitFor(() => expect(screen.getByTestId("collection-fact-active-jobs")).toHaveTextContent("1"));
    expect(screen.getByTestId("collection-share")).toBeInTheDocument();
    expect(screen.getByTestId("collection-cleanup")).toBeInTheDocument();
    expect(screen.getByTestId("collection-export")).toBeInTheDocument();
    // nothing can play: Play is off, and the page says why
    await waitFor(() => expect(screen.getByTestId("collection-listen-summary")).toHaveTextContent("2 can’t play right now"));
    expect(screen.getByTestId("collection-play")).toBeDisabled();
    // the monitoring profile picker stays hidden while profiles aren't available
    expect(screen.queryByRole("combobox", { name: "Monitoring profile" })).not.toBeInTheDocument();
  });

  it("keeps sharing and cleanup from people who only view it", async () => {
    api.get.mockResolvedValue(collection({ access: "view", scope: "shared", owner_name: "Sam" }));
    wrap(<CollectionDetail id={ID} />);
    expect(await screen.findByTestId("collection-title")).toBeInTheDocument();
    expect(screen.queryByTestId("collection-share")).not.toBeInTheDocument();
    expect(screen.queryByTestId("collection-cleanup")).not.toBeInTheDocument();
    expect(screen.getByTestId("collection-export")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("tab", { name: "Activity" }));
    expect(await screen.findByTestId("collection-activity-row")).toHaveTextContent("Collection created");
  });
});
