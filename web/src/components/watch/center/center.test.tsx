import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { ActivityEntry, CatalogState, MonitoredArtistView, MonitoredReleaseView, WatchOverview } from "@/lib/watch/center";
import type { ReleaseDetail as ReleaseDetailData } from "@/lib/watch/release";
import type { InboxItem, ReleaseSummary } from "@/lib/watch/types";
import { ArtistWatchPanel } from "../artist/artist-watch-panel";
import { ReleaseWatchPanel } from "../release/release-watch-panel";
import { WatchSettingsPage } from "../settings/settings-page";
import { WatchHome } from "../watch-home";
import { ActivityFeed } from "./activity";
import { MonitoredArtists } from "./monitored-artists";
import { MonitoredReleases } from "./monitored-releases";
import { ReleaseDetail } from "./release-detail";

let permissions = ["library.stream", "collections.use"];
const { overview, setWidgets, activity, artists, releases, release, forAlbum, follow, inbox, wishlist, watchSettings, monitoring, collections, prefs, workspace } = vi.hoisted(() => ({
  overview: vi.fn(),
  setWidgets: vi.fn(),
  activity: vi.fn(),
  artists: vi.fn(),
  releases: vi.fn(),
  release: vi.fn(),
  forAlbum: vi.fn(),
  follow: { pause: vi.fn(), resume: vi.fn(), refresh: vi.fn(), update: vi.fn(), remove: vi.fn(), monitorRelease: vi.fn(), pauseRelease: vi.fn(), resumeRelease: vi.fn(), refreshRelease: vi.fn(), unmonitorRelease: vi.fn() },
  inbox: { list: vi.fn(), bulk: vi.fn() },
  wishlist: vi.fn(),
  watchSettings: { get: vi.fn(), save: vi.fn() },
  monitoring: { unmonitorArtist: vi.fn(), refreshArtist: vi.fn(), updateArtist: vi.fn(), unmonitorAlbum: vi.fn(), serverSettings: vi.fn(), saveServerSettings: vi.fn() },
  collections: { pause: vi.fn(), resume: vi.fn(), archive: vi.fn() },
  prefs: { get: vi.fn(), update: vi.fn() },
  workspace: { addItem: vi.fn(), pin: vi.fn(), unpin: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/watch" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/watch/center", async (original) => {
  const actual = await original<typeof import("@/lib/watch/center")>();
  return {
    ...actual,
    centerApi: { overview: () => overview(), setWidgets: (b: unknown) => setWidgets(b), activity: (p: unknown) => activity(p), artists: (p: unknown) => artists(p), releases: (p: unknown) => releases(p) },
    watchSettingsApi: watchSettings,
  };
});
vi.mock("@/lib/watch/release", async (original) => {
  const actual = await original<typeof import("@/lib/watch/release")>();
  return { ...actual, watchReleaseApi: { ...actual.watchReleaseApi, detail: (id: string) => release(id), forAlbum: (id: string) => forAlbum(id) } };
});
vi.mock("@/lib/watch/engine", async (original) => {
  const actual = await original<typeof import("@/lib/watch/engine")>();
  return { ...actual, engineApi: { ...actual.engineApi, ...follow } };
});
vi.mock("@/lib/watch/discovery", async (original) => {
  const actual = await original<typeof import("@/lib/watch/discovery")>();
  return { ...actual, inboxApi: { ...actual.inboxApi, list: (p: unknown) => inbox.list(p), bulk: (...a: unknown[]) => inbox.bulk(...a) } };
});
// the settings sections that read the `watch` group directly share its query with the Server section
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const get = <T,>(path: string, options?: Parameters<typeof actual.api.get>[1]) => (path === "/settings/watch" ? (watchSettings.get() as Promise<T>) : actual.api.get<T>(path, options));
  return { ...actual, api: { ...actual.api, get } };
});
vi.mock("@/lib/watch/api", async (original) => {
  const actual = await original<typeof import("@/lib/watch/api")>();
  return { ...actual, watchPreferencesApi: prefs };
});
vi.mock("@/lib/collections/monitoring", async (original) => {
  const actual = await original<typeof import("@/lib/collections/monitoring")>();
  return { ...actual, monitoringApi: { ...actual.monitoringApi, ...monitoring }, profilesApi: { ...actual.profilesApi, list: () => Promise.resolve({ items: [] }) } };
});
vi.mock("@/lib/collections/api", async (original) => {
  const actual = await original<typeof import("@/lib/collections/api")>();
  return { ...actual, collectionsApi: { ...actual.collectionsApi, ...collections } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, ...workspace }, discoveryApi: { ...actual.discoveryApi, addWishlist: (b: unknown) => wishlist(b) } };
});

const RG = "0193a2b4-0000-7000-8000-0000000000b1";
const ARTIST = "0193a2b4-0000-7000-8000-0000000000a1";
const LOCAL_ONLY: CatalogState = { monitoring_enabled: false, requests_per_day: 2000, providers: ["MusicBrainz"], local_only: true };
const CHECKING: CatalogState = { monitoring_enabled: true, requests_per_day: 2000, providers: ["MusicBrainz"], local_only: false };

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function summary(over: Partial<ReleaseSummary> = {}): ReleaseSummary {
  return {
    release_group_id: RG, title: "Northern Lights", artist_name: "Aurora", artist_id: null, musicbrainz_artist_id: "mb-aurora", musicbrainz_release_group_id: null,
    primary_type: "album", secondary_types: [], date: "2027-03", date_precision: "month", date_confidence: "unconfirmed", release_timezone: null, lifecycle: "announced",
    lifecycle_changed_at: null, announced_at: null, released_at: null, checked_at: null, genres: [], album_id: null, artwork_url: null, followed: true, monitored: false, owned: false,
    ...over,
  }; // prettier-ignore
}

function artist(over: Partial<MonitoredArtistView>): MonitoredArtistView {
  return {
    follow_id: "f-1", name: "Aurora", artist_id: ARTIST, musicbrainz_artist_id: null, in_library: true, artwork_url: null, followed: true, followed_at: null, monitoring: "disabled",
    state: "off", paused_reason: null, monitoring_started_at: null, profile: null, acquisition_mode: "disabled", policy: {}, collection_id: null, completion: null,
    latest_release: null, upcoming_release: null, last_success_at: null, next_check_at: null, catalog_state: "none", last_error: null,
    ...over,
  }; // prettier-ignore
}

const MONITORED_POLICY = {
  mode: { value: "future" as const, source: "artist" as const },
  acquisition_mode: { value: "ask" as const, source: "profile" as const, limited: "auto_acquire_disabled" },
  refresh_interval_hours: { value: 168, source: "server" as const },
};

beforeEach(() => {
  permissions = ["library.stream", "collections.use"];
  vi.clearAllMocks();
  for (const fn of [...Object.values(follow), wishlist, ...Object.values(monitoring), ...Object.values(collections), ...Object.values(workspace)]) fn.mockResolvedValue(undefined);
  inbox.list.mockResolvedValue({ items: [], next_cursor: null, counts: {}, unavailable: [] });
  inbox.bulk.mockImplementation((keys: string[]) => Promise.resolve({ done: keys, failed: [] }));
  forAlbum.mockResolvedValue({ items: [], next_cursor: null });
});

// --- overview -------------------------------------------------------------------------------------------------------

function view(over: Partial<WatchOverview> = {}): WatchOverview {
  return {
    metrics: { pending_approvals: 2, acquisition_opportunities: 0, temporary_quality_fallbacks: 1 },
    unavailable: ["monitored_artists", "upcoming_releases", "releases_this_week", "newly_discovered_recordings", "recently_completed_releases", "active_monitoring_jobs", "provider_failures", "deferred_jobs", "monitoring_request_usage"],
    pages: ["overview", "artists", "releases", "activity", "settings"],
    widgets: { widgets: [], hidden: [] },
    pinned: false,
    catalog: LOCAL_ONLY,
    ...over,
  };
}

describe("overview", () => {
  it("shows only the metrics the server computed, names the others and says nothing is checked here", async () => {
    overview.mockResolvedValue(view());
    wrap(<WatchHome />);
    expect(await screen.findByTestId("watch-metric-pending_approvals")).toHaveTextContent("2Pending approvals");
    expect(screen.getByTestId("watch-metric-acquisition_opportunities")).toHaveTextContent("0");
    expect(screen.queryByTestId("watch-metric-monitored_artists")).toBeNull();
    expect(screen.getByTestId("watch-metrics-unavailable")).toHaveTextContent("Not available on this server yet: Monitored artists");
    expect(screen.getByTestId("watch-local-only")).toHaveTextContent("monitoring is turned off");
    // links go to built pages the person may open
    const links = within(screen.getByTestId("watch-pages")).getAllByRole("link").map((a) => a.textContent);
    expect(links).toEqual(["Monitored artists", "Monitored releases", "Activity", "Settings"]);
    expect(screen.getByTestId("watch-metric-pending_approvals").querySelector("a")).toHaveAttribute("href", "/collections/review");
    // a listener without collections.use: no review link, no Monitored releases
  });

  it("leaves out links a listener can't open", async () => {
    permissions = ["library.stream"];
    overview.mockResolvedValue(view({ catalog: CHECKING }));
    wrap(<WatchHome />);
    await screen.findByTestId("watch-metric-pending_approvals");
    expect(screen.getByTestId("watch-metric-pending_approvals").querySelector("a")).toBeNull();
    expect(within(screen.getByTestId("watch-pages")).queryByText("Monitored releases")).toBeNull();
    expect(screen.queryByTestId("watch-local-only")).toBeNull();
  });

  it("pins Watch to the sidebar and saves the widgets' order", async () => {
    overview.mockResolvedValue(view());
    setWidgets.mockResolvedValue({});
    const user = userEvent.setup();
    wrap(<WatchHome />);
    await user.click(await screen.findByTestId("watch-pin"));
    await waitFor(() => expect(workspace.pin).toHaveBeenCalledWith("page:watch"));
    expect(workspace.addItem).toHaveBeenCalledWith("page:watch");
    await user.click(screen.getByTestId("watch-customize"));
    const dialog = await screen.findByTestId("watch-widgets-dialog");
    await user.click(within(dialog).getByRole("button", { name: "Move Upcoming releases up" }));
    await user.click(within(dialog).getByRole("checkbox", { name: /Deferred jobs/ }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(setWidgets).toHaveBeenCalled());
    const body = setWidgets.mock.calls[0][0] as { widgets: string[]; hidden: string[] };
    expect(body.widgets.slice(0, 2)).toEqual(["upcoming_releases", "monitored_artists"]);
    expect(body.hidden).toEqual(["deferred_jobs"]);
  });

  it("says when every number is hidden", async () => {
    overview.mockResolvedValue(view({ widgets: { widgets: [], hidden: ["pending_approvals", "acquisition_opportunities", "temporary_quality_fallbacks"] }, pinned: true }));
    wrap(<WatchHome />);
    expect(await screen.findByText("Every number is hidden")).toBeInTheDocument();
    expect(screen.getByTestId("watch-pin")).toHaveTextContent("Unpin from sidebar");
  });
});

// --- monitored artists ----------------------------------------------------------------------------------------------

describe("monitored artists", () => {
  const rows = [
    artist({ follow_id: "f-a", name: "Aurora" }),
    artist({ follow_id: "f-b", name: "Boards", artist_id: "0193a2b4-0000-7000-8000-0000000000a2", monitoring: "future", state: "active", policy: MONITORED_POLICY, profile: { id: "p", name: "Album Collector", official: true }, last_success_at: "2026-12-01T10:00:00Z", catalog_state: "ok" }),
    artist({ follow_id: "f-c", name: "Cirrus", artist_id: null, in_library: false, followed: false, musicbrainz_artist_id: "0193a2b4-0000-7000-8000-0000000000c9", monitoring: "future", state: "active", latest_release: summary({ title: "Latest", lifecycle: "released", date: "2025-05-01", date_precision: "day", date_confidence: "official" }), upcoming_release: summary({ title: "Next" }) }),
    artist({ follow_id: "f-d", name: "Delta", artist_id: "0193a2b4-0000-7000-8000-0000000000a4", monitoring: "future", state: "paused", paused_reason: "person" }),
  ];

  it("lists follows and monitors with their state, releases, policy and last check", async () => {
    artists.mockResolvedValue({ items: rows, next_cursor: null, catalog: CHECKING });
    const user = userEvent.setup();
    wrap(<MonitoredArtists />);
    const items = await screen.findAllByTestId("monitored-artist");
    expect(items.map((li) => li.getAttribute("data-state"))).toEqual(["off", "active", "active", "paused"]);
    expect(within(items[0]).getByText(/Not monitored/)).toBeInTheDocument();
    expect(within(items[0]).queryByRole("button", { name: /Stop monitoring/ })).toBeNull();
    expect(within(items[2]).getByText("Not in your library")).toBeInTheDocument();
    expect(within(items[2]).getByRole("link", { name: "Latest" })).toHaveAttribute("href", `/watch/releases/${RG}`);
    expect(within(items[2]).getByText(/March 2027 · Unconfirmed/)).toBeInTheDocument();
    expect(within(items[3]).getByRole("button", { name: "Resume monitoring Delta" })).toBeInTheDocument();
    await user.click(within(items[1]).getByRole("button", { name: "Effective policy" }));
    const policy = await within(items[1]).findByTestId("monitored-artist-policy");
    expect(policy).toHaveTextContent("Future releases");
    expect(policy).toHaveTextContent("Set for this artist");
    expect(policy).toHaveTextContent("Lowered to Ask for approval");
    expect(artists).toHaveBeenCalledWith(expect.objectContaining({ filter: "all" }));
  });

  it("stops a library artist through Collections and one outside the library through Watch", async () => {
    artists.mockResolvedValue({ items: rows, next_cursor: null, catalog: CHECKING });
    const user = userEvent.setup();
    wrap(<MonitoredArtists />);
    await user.click(await screen.findByRole("button", { name: "Stop monitoring Boards" }));
    expect(await screen.findByText(/Your music, playlists and favorites stay/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop monitoring" }));
    await waitFor(() => expect(monitoring.unmonitorArtist).toHaveBeenCalledWith("0193a2b4-0000-7000-8000-0000000000a2"));
    await user.click(screen.getByRole("button", { name: "Stop monitoring Cirrus" }));
    await user.click(await screen.findByRole("button", { name: "Stop monitoring" }));
    await waitFor(() => expect(follow.update).toHaveBeenCalledWith("f-c", { monitoring: { mode: "disabled" } }));
  });

  it("pauses a selection, skipping rows it doesn't apply to", async () => {
    artists.mockResolvedValue({ items: rows, next_cursor: null, catalog: CHECKING });
    const user = userEvent.setup();
    wrap(<MonitoredArtists />);
    for (const name of ["Aurora", "Boards", "Delta"]) await user.click(await screen.findByRole("checkbox", { name: `Select ${name}` }));
    const bar = screen.getByTestId("monitored-artists-bulk");
    expect(bar).toHaveTextContent("3 selected");
    await user.click(within(bar).getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(follow.pause).toHaveBeenCalledTimes(1));
    expect(follow.pause).toHaveBeenCalledWith("f-b");
  });

  it("filters and labels a server that checks no catalog", async () => {
    artists.mockResolvedValue({ items: [rows[2]], next_cursor: null, catalog: LOCAL_ONLY });
    const user = userEvent.setup();
    wrap(<MonitoredArtists />);
    expect(await screen.findByTestId("watch-local-only")).toBeInTheDocument();
    expect(screen.getByText(/Not checked: this server checks no catalog/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Refresh Cirrus" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Paused" }));
    await waitFor(() => expect(artists).toHaveBeenLastCalledWith(expect.objectContaining({ filter: "paused" })));
  });

  it("shows a listener their follows without monitoring actions", async () => {
    permissions = ["library.stream"];
    artists.mockResolvedValue({ items: [rows[1]], next_cursor: null, catalog: CHECKING });
    wrap(<MonitoredArtists />);
    await screen.findByTestId("monitored-artist");
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /^(Pause|Stop) monitoring/ })).toBeNull();
  });
});

// --- monitored releases ---------------------------------------------------------------------------------------------

describe("monitored releases", () => {
  function row(over: Partial<MonitoredReleaseView>): MonitoredReleaseView {
    return {
      collection_id: "c-1", name: "Album One", kind: "release_group", state: "active", monitoring: "full", acquisition_mode: "disabled", profile: null, policy: {},
      completion: 50, eligible: 10, satisfied: 5, release_group_id: RG, album_id: null, artist_id: null, artist_name: "Calm", release: summary({ title: "Album One" }),
      refreshed_at: null, last_success_at: null, next_check_at: null,
      ...over,
    }; // prettier-ignore
  }

  it("pauses through the release's collection and stops an unowned release through Watch", async () => {
    releases.mockResolvedValue({ items: [row({}), row({ collection_id: "c-2", name: "Owned", album_id: "al-1", state: "paused", release: null, release_group_id: null })], next_cursor: null, catalog: CHECKING });
    const user = userEvent.setup();
    wrap(<MonitoredReleases />);
    const items = await screen.findAllByTestId("monitored-release");
    expect(within(items[0]).getByRole("link", { name: "Album One" })).toHaveAttribute("href", `/watch/releases/${RG}`);
    expect(within(items[0]).getByText("Announced")).toBeInTheDocument();
    expect(within(items[1]).getByRole("link", { name: "Owned" })).toHaveAttribute("href", "/collections/c-2");
    await user.click(within(items[0]).getByRole("button", { name: "Pause Album One" }));
    await waitFor(() => expect(collections.pause).toHaveBeenCalledWith("c-1"));
    await user.click(within(items[0]).getByRole("button", { name: "Stop monitoring Album One" }));
    await user.click(await screen.findByRole("button", { name: "Stop monitoring" }));
    await waitFor(() => expect(follow.unmonitorRelease).toHaveBeenCalledWith(RG));
    await user.click(within(items[1]).getByRole("button", { name: "Stop monitoring Owned" }));
    await user.click(await screen.findByRole("button", { name: "Stop monitoring" }));
    await waitFor(() => expect(monitoring.unmonitorAlbum).toHaveBeenCalledWith("al-1"));
  });
});

// --- activity -------------------------------------------------------------------------------------------------------

describe("activity", () => {
  const entries: ActivityEntry[] = [
    { id: "e1", source: "change", kind: "lifecycle", at: "2026-12-01T10:00:00Z", title: "Release status changed", subtitle: "Northern Lights", count: 1, release_group_id: RG, artist_id: ARTIST, musicbrainz_artist_id: null, collection_id: null, details: { field: "lifecycle", old_value: "announced", new_value: "released" } },
    { id: "e2", source: "history", kind: "followed", at: "2026-11-30T10:00:00Z", title: "Artist followed", subtitle: "Aurora", count: 2, release_group_id: null, artist_id: ARTIST, musicbrainz_artist_id: null, collection_id: null, details: {} },
  ];

  it("shows history and catalog changes with links, and pages on", async () => {
    activity.mockResolvedValueOnce({ items: entries, next_cursor: "next" }).mockResolvedValueOnce({ items: [], next_cursor: null });
    const user = userEvent.setup();
    wrap(<ActivityFeed />);
    const rows = await screen.findAllByTestId("watch-activity-entry");
    expect(rows.map((r) => r.getAttribute("data-source"))).toEqual(["change", "history"]);
    expect(within(rows[0]).getByRole("link", { name: "Northern Lights" })).toHaveAttribute("href", `/watch/releases/${RG}`);
    expect(within(rows[0]).getByText("Status: announced → released")).toBeInTheDocument();
    expect(within(rows[1]).getByText("×2")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => expect(activity).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "next" })));
  });

  it("narrows to one artist and by date, and refuses a reversed range", async () => {
    activity.mockResolvedValue({ items: [], next_cursor: null });
    const user = userEvent.setup();
    wrap(<ActivityFeed fixed={{ artist_id: ARTIST }} embedded />);
    expect(await screen.findByText("No activity for this artist yet")).toBeInTheDocument();
    expect(activity).toHaveBeenCalledWith(expect.objectContaining({ artist_id: ARTIST, kind: [] }));
    const from = screen.getByLabelText("From");
    await user.type(from, "2026-05-02");
    await waitFor(() => expect(activity).toHaveBeenLastCalledWith(expect.objectContaining({ since: "2026-05-02T00:00:00Z" })));
    await user.type(screen.getByLabelText("To"), "2026-05-01");
    expect(await screen.findByText("Choose a day after the first one.")).toBeInTheDocument();
  });
});

// --- release page ---------------------------------------------------------------------------------------------------

function detail(over: Partial<ReleaseDetailData> = {}): ReleaseDetailData {
  return {
    summary: summary(),
    editions: [{ id: "ed-1", title: "Northern Lights", format: "Digital", country: "XW", date: "2027-03", date_precision: "month", label: "Label One", catalog_number: null, status: "official", track_count: 2, album_id: null, providers: ["musicbrainz"] }],
    sources: [{ provider: "musicbrainz", kind: "release_group", external_id: "x", state: "ok", edition_id: null, checked_at: "2026-12-01T10:00:00Z", date: "2027-03" }],
    date_history: [{ observed_at: "2026-11-01T10:00:00Z", provider: "musicbrainz", edition_id: null, old_value: "2027", new_value: "2027-03", old_precision: "year", new_precision: "month", confidence: "unconfirmed" }],
    changes: [],
    tracks: [
      { position: 1, disc: 1, title: "First light", recording_mbid: null, available_since: "2026-10-01", owned_track_id: null, missing_recording_id: null, state: "released" },
      { position: 2, disc: 1, title: "Polar", recording_mbid: null, available_since: null, owned_track_id: null, missing_recording_id: null, state: "upcoming" },
    ],
    completion: { owned: 0, released: 1, total: 2, partial: true, edition_id: "ed-1" },
    collection_id: null,
    acquisition: null,
    quality: null,
    storage: null,
    regions: null,
    ...over,
  };
}

function inboxItem(over: Partial<InboxItem>): InboxItem {
  return {
    item_key: `rg:${RG}`, kind: "new_release", title: "Northern Lights", subtitle: "Aurora", source: "changes", observed_at: "2026-12-01T10:00:00Z", reasons: [],
    actions: ["monitor_release", "dismiss", "snooze", "ignore", "done"], playable: false, release_group_id: RG, artist_id: null, musicbrainz_artist_id: null, track_id: null,
    external_recording_id: null, music_video_id: null, target_id: null, collection_id: null, missing_recording_id: null, change_event_id: null, score: null, state: null,
    snooze_until: null, details: {},
    ...over,
  }; // prettier-ignore
}

describe("release page", () => {
  it("shows a release that isn't in the library, labels sections this server doesn't have", async () => {
    release.mockResolvedValue(detail());
    const user = userEvent.setup();
    wrap(<ReleaseDetail id={RG} />);
    expect(await screen.findByRole("heading", { name: "Northern Lights" })).toBeInTheDocument();
    expect(screen.getByTestId("watch-release-date")).toHaveTextContent("March 2027 · Unconfirmed");
    expect(screen.getByTestId("watch-release-header")).toHaveTextContent("Not in your library");
    expect(screen.getByTestId("watch-release-acquisition")).toHaveTextContent("isn’t available on this server");
    expect(screen.getByTestId("watch-release-quality")).toHaveTextContent("isn’t available on this server");
    expect(screen.getByTestId("watch-release-regions")).toHaveTextContent("isn’t available on this server");
    expect(screen.getByTestId("watch-release-dates")).toHaveTextContent("2027 → March 2027");
    expect(screen.queryByTestId("watch-release-local")).toBeNull();
    // the panel's completeness part (release page only)
    expect(await screen.findByTestId("release-watch-completeness")).toHaveTextContent("0 of 2 tracks in your library · 1 released so far · partly released");
    await user.click(screen.getByRole("button", { name: "Add First light to your wishlist" }));
    await waitFor(() => expect(wishlist).toHaveBeenCalledWith({ title: "First light", artists: ["Aurora"], album: "Northern Lights" }));
    expect(screen.queryByRole("button", { name: "Add Polar to your wishlist" })).toBeNull();
    // nothing in the Discovery Inbox about it: no Approve or Dismiss, only the way to the inbox
    await waitFor(() => expect(inbox.list).toHaveBeenCalledWith({ release_group_id: RG, state: "open", limit: 100 }));
    const actions = screen.getByTestId("watch-release-actions");
    expect(within(actions).queryByRole("button", { name: /Approve/ })).toBeNull();
    expect(within(actions).queryByRole("button", { name: "Dismiss from Discovery Inbox" })).toBeNull();
    expect(within(actions).getByRole("link", { name: "Discovery Inbox" })).toHaveAttribute("href", "/watch/inbox");
  });

  it("approves and dismisses only through the Discovery Inbox items that offer it", async () => {
    release.mockResolvedValue(detail());
    inbox.list.mockResolvedValue({
      items: [inboxItem({}), inboxItem({ item_key: "missing:m-1", kind: "approval", source: "review", missing_recording_id: "m-1", actions: ["approve", "dismiss", "snooze", "ignore", "done"] })],
      next_cursor: null,
      counts: {},
      unavailable: [],
    });
    const user = userEvent.setup();
    wrap(<ReleaseDetail id={RG} />);
    await user.click(await screen.findByRole("button", { name: "Approve download" }));
    await waitFor(() => expect(inbox.bulk).toHaveBeenCalledWith(["missing:m-1"], "approve"));
    await user.click(screen.getByRole("button", { name: "Dismiss from Discovery Inbox" }));
    await waitFor(() => expect(inbox.bulk).toHaveBeenLastCalledWith([`rg:${RG}`, "missing:m-1"], "dismiss"));
  });

  it("shows Sonara Quality's compliance by state", async () => {
    release.mockResolvedValue(detail({ quality: { compliance: { unknown: 1, preferred: 2, below_minimum: 1 }, upgrade_available: 1, assessed: 3, owned: 4 } }));
    wrap(<ReleaseDetail id={RG} />);
    const quality = await screen.findByTestId("watch-release-compliance");
    const rows = Array.from(quality.querySelectorAll("[data-compliance]")).map((r) => r.textContent);
    expect(rows).toEqual(["Preferred2 tracks", "Below the minimum1 track", "Not assessed yet1 track"]);
    expect(quality).toHaveTextContent("Upgrade available1 track");
    expect(quality).toHaveTextContent("Assessed3 of 4 tracks you own");
  });

  it("labels a release without catalog sources", async () => {
    release.mockResolvedValue(detail({ sources: [], summary: summary({ owned: true, album_id: "al-1", lifecycle: "released", date: "2020-01-01", date_precision: "day", date_confidence: null }) }));
    wrap(<ReleaseDetail id={RG} />);
    expect(await screen.findByTestId("watch-release-local")).toHaveTextContent("No catalog source lists this release here");
    expect(screen.getByRole("link", { name: "In your library" })).toHaveAttribute("href", "/albums/al-1");
  });

  it("says when release pages aren't on this server, and when a release isn't found", async () => {
    release.mockRejectedValueOnce(new ApiError({ status: 501, code: "not_supported", message: "Release details aren't available." }));
    const first = wrap(<ReleaseDetail id={RG} />);
    expect(await screen.findByText("Release pages aren’t available on this server yet")).toBeInTheDocument();
    first.unmount();
    release.mockRejectedValueOnce(new ApiError({ status: 404, code: "not_found", message: "Not found." }));
    wrap(<ReleaseDetail id={RG} />);
    expect(await screen.findByText("Release not found")).toBeInTheDocument();
  });

  it("keeps the completeness part off the album page, which has its own, and links to the release's page", async () => {
    forAlbum.mockResolvedValue({ items: [summary({ album_id: "al-1", owned: true })], next_cursor: null });
    wrap(<ReleaseWatchPanel albumId="al-1" title="Album" surface="album" />);
    expect(await screen.findByTestId("release-watch-page-link")).toHaveAttribute("href", `/watch/releases/${RG}`);
    expect(screen.queryByRole("heading", { name: "Completeness" })).toBeNull();
    expect(screen.queryByTestId("release-watch-completeness")).toBeNull();
    // one client and one query for the album's release, whichever part asks
    expect(forAlbum.mock.calls.every(([id]) => id === "al-1")).toBe(true);
  });
});

// --- artist panel ---------------------------------------------------------------------------------------------------

describe("artist panel", () => {
  it.each([
    ["neither", [], /You don’t follow or monitor Aurora/],
    ["followed only", [artist({})], /You follow Aurora without monitoring/],
    ["monitored only", [artist({ followed: false, monitoring: "future", state: "active", policy: MONITORED_POLICY })], /You monitor Aurora without following them/],
    ["both", [artist({ monitoring: "future", state: "paused", paused_reason: "person", policy: MONITORED_POLICY })], /You follow and monitor Aurora. Monitoring is paused/],
  ])("explains %s", async (_, items, text) => {
    artists.mockResolvedValue({ items, next_cursor: null, catalog: CHECKING });
    wrap(<ArtistWatchPanel artistId={ARTIST} name="Aurora" />);
    const part = await screen.findByTestId("artist-watch-policy");
    await waitFor(() => expect(part).toHaveTextContent(text));
    const monitored = items.length > 0 && items[0].state !== "off";
    expect(screen.queryByTestId("artist-watch-policy-list") !== null).toBe(monitored);
    expect(artists).toHaveBeenCalledWith(expect.objectContaining({ artist_id: ARTIST }));
  });

  it("leaves out the monitoring settings without collections.use, and isn't shown without library.stream", async () => {
    permissions = ["library.stream"];
    const first = wrap(<ArtistWatchPanel artistId={ARTIST} name="Aurora" />);
    expect(await screen.findByRole("heading", { name: "Following" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Monitoring settings" })).toBeNull();
    expect(artists).not.toHaveBeenCalled();
    first.unmount();
    permissions = [];
    const { container } = wrap(<ArtistWatchPanel artistId={ARTIST} name="Aurora" />);
    expect(container).toBeEmptyDOMElement();
  });
});

// --- settings -------------------------------------------------------------------------------------------------------

describe("settings", () => {
  // the `watch` group with the server's defaults (every section reads its own keys from it)
  const WATCH_GROUP = {
    batch_detection: true, batch_detection_days: 30, provider_requests_per_day: { musicbrainz: 2000, deezer: 2000, listenbrainz: 24 }, interval_due_hours: 4, due_window_days: 3,
    interval_near_hours: 24, near_days: 30, interval_far_hours: 168, active_days: 180, interval_inactive_hours: 336, jitter_pct: 15, backoff_min_minutes: 60, backoff_max_hours: 168,
    release_retry_hours: [1, 6, 24, 72], max_followed_artists_per_user: 500, max_targets_per_user: 100, max_compositions_per_user: 50, max_labels_per_user: 25,
    max_credit_targets_per_user: 10, max_searches_per_user: 10, max_feeds_per_user: 25, max_channels_per_user: 25, max_module_targets_per_user: 25, max_discoveries_per_refresh: 50,
    search_results_per_run: 25, search_min_interval_hours: 24, feed_interval_minutes: 360, channel_feeds_enabled: true, enrollment_confirm_over: 10, calendar_feeds_enabled: true,
    max_calendar_feeds_per_user: 5, reminder_offsets_days: [7, 1, 0], radar_refresh_hours: 24, radar_size: 50, radar_age_days: 14, snapshot_keep_weeks: 8, digest_frequency: "daily",
    change_events_days: 400, ledger_days: 400, inbox_state_days: 365, usage_days: 90,
  }; // prettier-ignore
  const preferences = { regions: ["DE"], languages: ["de"], reminders: true, reminder_offsets: null, quiet_hours: { enabled: false, start: "22:00", end: "07:00" }, personalization: true, default_sort: "chronological" as const, default_profile_id: null, radar: {} as never, generated_playlists: {}, calendar: {} as never, relevance_weights: {}, events: {} };

  it("composes the person's preferences and, for administrators, the server's settings", async () => {
    permissions = ["library.stream", "collections.use", "acquisition.manage"];
    prefs.get.mockResolvedValue(preferences);
    prefs.update.mockResolvedValue({ ...preferences, regions: ["DE", "US"] });
    monitoring.serverSettings.mockResolvedValue({ monitoring_enabled: false, refresh_interval_hours: 168, catalog_requests_per_run: 60, catalog_requests_per_day: 2000, max_monitored_artists_per_user: 50, max_monitored_releases_per_user: 200, history_days: 400 });
    monitoring.saveServerSettings.mockImplementation((body: unknown) => Promise.resolve(body));
    watchSettings.get.mockResolvedValue(WATCH_GROUP);
    // like the real save: the group as it is now, the changes merged in, written and returned whole (every section of
    // the page shares this query, so a partial answer here would leave the others without their keys)
    watchSettings.save.mockImplementation((changes: object) => Promise.resolve({ ...WATCH_GROUP, ...changes }));
    const user = userEvent.setup();
    wrap(<WatchSettingsPage />);
    const sections = await screen.findAllByRole("region");
    const labels = sections.map((s) => s.getAttribute("aria-label"));
    expect(labels[0]).toBe("Your preferences");
    expect(labels.slice(-2)).toEqual(["Server", "How notifications reach you"]);
    expect(screen.getByTestId("watch-delivery-channels")).toHaveTextContent("Email and push: available through a notification module");
    expect(screen.getByTestId("watch-delivery-channels")).toHaveTextContent("Desktop notifications: not available yet");
    // preferences
    const regions = await screen.findByLabelText(/Regions/);
    await user.clear(regions);
    await user.type(regions, "de, us");
    await user.click(screen.getByRole("button", { name: "Save preferences" }));
    await waitFor(() => expect(prefs.update).toHaveBeenCalledWith(expect.objectContaining({ regions: ["de", "us"], personalization: true, default_sort: "chronological" })));
    // The default profile has one control (Automation): this form never sends it back.
    expect(prefs.update.mock.calls[0][0]).not.toHaveProperty("default_profile_id");
    // Languages are stored but nothing uses them: no control offers them and the form leaves the stored value alone.
    expect(screen.queryByLabelText(/Languages/)).not.toBeInTheDocument();
    expect(prefs.update.mock.calls[0][0]).not.toHaveProperty("languages");
    // server: the collections group is read again and written whole, with these keys merged
    await user.click(await screen.findByRole("switch", { name: "Monitoring" }));
    await user.click(screen.getByRole("button", { name: "Save catalog checks" }));
    await waitFor(() => expect(monitoring.saveServerSettings).toHaveBeenCalledWith(expect.objectContaining({ monitoring_enabled: true, history_days: 400, catalog_requests_per_day: 2000 })));
    const retries = screen.getByLabelText("Retries after a release");
    await user.clear(retries);
    await user.type(retries, "2, 12");
    await user.click(screen.getByRole("button", { name: "Save release week and retention" }));
    await waitFor(() => expect(watchSettings.save).toHaveBeenCalledWith(expect.objectContaining({ release_retry_hours: [2, 12], usage_days: 90 })));
  });

  it("shows a listener only their own preferences", async () => {
    permissions = ["library.stream"];
    prefs.get.mockResolvedValue(preferences);
    wrap(<WatchSettingsPage />);
    expect(await screen.findByTestId("watch-preferences")).toBeInTheDocument();
    expect(screen.queryByText("Default monitoring profile")).toBeNull();
    expect(screen.queryByTestId("watch-server-settings")).toBeNull();
    expect(monitoring.serverSettings).not.toHaveBeenCalled();
  });
});
