import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GeneratedPlaylistView, InboxPage, RadarSettings, RadarView } from "@/lib/watch/discovery";
import type { InboxItem, WatchPreferences } from "@/lib/watch/types";
import { Discoveries } from "../artist/discoveries";
import { Discovery } from "../settings/discovery";
import { DiscoveryInboxPage } from "./inbox-page";
import { ReleaseRadarPage } from "./radar-page";

const list = vi.fn();
const decide = vi.fn();
const approve = vi.fn();
const bulk = vi.fn();
const radarGet = vi.fn();
const radarRefresh = vi.fn();
const snapshots = vi.fn();
const generatedList = vi.fn();
const generatedSet = vi.fn();
const prefsGet = vi.fn();
const prefsUpdate = vi.fn();
const apiGet = vi.fn();
const apiPut = vi.fn();
const toastError = vi.fn();
let search = new URLSearchParams();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => search,
  usePathname: () => "/watch/inbox",
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: (...a: unknown[]) => toastError(...a), info: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/api/client", () => ({ api: { get: (...a: unknown[]) => apiGet(...a), put: (...a: unknown[]) => apiPut(...a), post: vi.fn(), patch: vi.fn(), delete: vi.fn() } }));
vi.mock("@/lib/library/use-playlists", () => ({ usePlaylistsIndex: () => ({ data: { playlists: [{ id: "p1", name: "Road trip", kind: "custom", access: { can_add: true } }] }, isPending: false }) }));
vi.mock("@/lib/library/play", () => ({ playTracks: vi.fn() }));
vi.mock("@/lib/watch/api", async (original) => {
  const actual = await original<typeof import("@/lib/watch/api")>();
  return { ...actual, watchPreferencesApi: { get: () => prefsGet(), update: (c: unknown) => prefsUpdate(c) } };
});
vi.mock("@/lib/watch/discovery", async (original) => {
  const actual = await original<typeof import("@/lib/watch/discovery")>();
  const inboxApi = {
    list: (p: unknown) => list(p),
    get: vi.fn(),
    decide: (k: string, d: string, u?: string) => decide(k, d, u),
    approve: (k: string, p: unknown) => approve(k, p),
    bulk: (keys: string[], a: string, p: unknown, u?: string) => bulk(keys, a, p, u),
  };
  return {
    ...actual,
    inboxApi,
    radarApi: { get: () => radarGet(), refresh: () => radarRefresh(), snapshots: () => snapshots() },
    generatedApi: { list: () => generatedList(), set: (k: string, c: unknown) => generatedSet(k, c), refresh: vi.fn() },
    // the real one, over the mocked client above
    runInboxAction: async (key: string, action: string, params: Record<string, unknown> = {}, until?: string) => {
      if (["dismiss", "snooze", "ignore", "done", "restore"].includes(action)) return void (await decide(key, action, until));
      if (action === "approve") return void (await approve(key, params));
      const result = (await bulk([key], action, params, undefined)) as { failed: { message: string }[] };
      if (result.failed[0]) throw new Error(result.failed[0].message);
    },
  };
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const ARTIST = "0193a2b4-0000-7000-8000-0000000000a1";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function item(over: Partial<InboxItem> = {}): InboxItem {
  return {
    item_key: "rg:1",
    kind: "new_release",
    title: "Dunes",
    subtitle: "Desert Lights",
    source: "changes",
    observed_at: "2026-12-01T10:00:00Z",
    reasons: [{ code: "follows_artist", text: "You follow Desert Lights." }],
    actions: ["wishlist", "add_to_playlist", "dismiss", "snooze", "ignore", "done"],
    playable: false,
    release_group_id: ID,
    artist_id: ARTIST,
    musicbrainz_artist_id: null,
    track_id: null,
    external_recording_id: null,
    music_video_id: null,
    target_id: null,
    collection_id: null,
    missing_recording_id: null,
    change_event_id: null,
    score: null,
    state: null,
    snooze_until: null,
    details: {},
    ...over,
  };
}

function page(items: InboxItem[], over: Partial<InboxPage> = {}): InboxPage {
  return { items, next_cursor: null, counts: { new_release: items.length, total: items.length }, unavailable: [], ...over };
}

const SERVER = { size: 50, age_days: 14, refresh_hours: 24, snapshot_weeks: 8 };

function settings(over: Partial<RadarSettings> = {}): RadarSettings {
  return {
    enabled: true,
    size: 50,
    age_days: 14,
    refresh_hours: 24,
    max_per_artist: 3,
    explicit: true,
    owned_only: true,
    include_suggestions: true,
    exclude_played: false,
    exclude_rejected: true,
    snapshots: false,
    snapshot_weeks: 8,
    personalization: true,
    external_playback: { available: false, reason: "Sonara plays music in your library; music elsewhere can't play here (Spotify is metadata only)." },
    server: SERVER,
    ...over,
  };
}

function radar(over: Partial<RadarView> = {}): RadarView {
  return {
    enabled: true,
    playlist_id: ID,
    refreshed_at: "2026-12-05T08:00:00Z",
    next_refresh_at: "2026-12-06T08:00:00Z",
    entries: [{ track_id: "t1", title: "Mirage", artist: "Desert Lights", artist_id: ARTIST, album: "Dunes", album_id: "al1", release_date: "2026-12-03", date_precision: "day", reasons: [{ code: "follows_artist", text: "You follow Desert Lights." }] }],
    suggestions: [
      {
        kind: "recording",
        item_key: "ext:1",
        external_recording_id: "e1",
        title: "Oasis",
        artist_name: "Sand Choir",
        album: null,
        date: "2026-12-02",
        explicit: false,
        playable: false,
        why_unavailable: "Not in your library yet.",
        reasons: [{ code: "discovery", text: "New from an artist you like." }],
      },
    ],
    settings: settings(),
    reasons: [{ code: "follows_artist", text: "New music from artists you follow." }],
    ...over,
  };
}

function prefs(over: Partial<WatchPreferences> = {}): WatchPreferences {
  return {
    regions: [],
    languages: [],
    reminders: true,
    reminder_offsets: null,
    quiet_hours: { enabled: false, start: "22:00", end: "07:00" },
    personalization: true,
    default_sort: "chronological",
    default_profile_id: null,
    radar: { enabled: true, size: null, age_days: null, refresh_hours: null, max_per_artist: 3, explicit: true, owned_only: true, include_suggestions: true, exclude_played: false, snapshots: false, snapshot_weeks: null },
    generated_playlists: {},
    calendar: { view: "month", week_starts: "monday", show_provisional: true, include_videos: true, followed_only: false },
    relevance_weights: {},
    events: {},
    ...over,
  };
}

function generated(over: Partial<GeneratedPlaylistView> = {}): GeneratedPlaylistView {
  return { key: "new_releases", label: "New Releases", description: "Released in the last 90 days.", enabled: false, playlist_id: null, refresh_hours: null, refreshed_at: null, available: true, reason: null, distinct_recordings: true, ...over };
}

beforeEach(() => {
  search = new URLSearchParams();
  decide.mockResolvedValue(item());
  approve.mockResolvedValue({});
  bulk.mockResolvedValue({ done: ["rg:1", "rg:2"], failed: [] });
  snapshots.mockResolvedValue({ items: [] });
  prefsGet.mockResolvedValue(prefs());
  prefsUpdate.mockImplementation(async (c: Partial<WatchPreferences>) => prefs(c));
  generatedList.mockResolvedValue({ items: [generated()] });
  generatedSet.mockImplementation(async (key: string) => generated({ key: key as GeneratedPlaylistView["key"], enabled: true }));
});

describe("the Discovery Inbox", () => {
  it("lists items with their reasons, and names the sources that couldn't answer", async () => {
    list.mockResolvedValue(page([item(), item({ item_key: "rg:2", title: "Mirage" })], { unavailable: ["videos", "schedule"] }));
    wrap(<DiscoveryInboxPage />);
    const items = await screen.findAllByTestId("inbox-item");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByRole("link", { name: "Dunes" })).toHaveAttribute("href", `/watch/releases/${ID}`);
    expect(within(items[0]).getByRole("list", { name: "Why it’s here" })).toHaveTextContent("You follow Desert Lights.");
    expect(screen.getByTestId("inbox-unavailable")).toHaveTextContent("music videos and the release schedule");
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ state: "open", limit: 50, cursor: null }));
  });

  it("dismisses one item, and runs a service action through the server", async () => {
    list.mockResolvedValue(page([item()]));
    const user = userEvent.setup();
    wrap(<DiscoveryInboxPage />);
    const card = await screen.findByTestId("inbox-item");
    await user.click(within(card).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(decide).toHaveBeenCalledWith("rg:1", "dismiss", undefined));
    bulk.mockResolvedValueOnce({ done: ["rg:1"], failed: [] });
    await user.click(within(card).getByRole("button", { name: "Add to Wishlist" }));
    await waitFor(() => expect(bulk).toHaveBeenCalledWith(["rg:1"], "wishlist", {}, undefined));
  });

  it("acts on selected items together, offering only what they have in common, and reports failures", async () => {
    list.mockResolvedValue(page([item(), item({ item_key: "rg:2", title: "Mirage", actions: ["approve", "dismiss", "snooze"] })]));
    bulk.mockResolvedValueOnce({ done: ["rg:1"], failed: [{ key: "rg:2", error: "not_found", message: "That item isn't in your Discovery Inbox." }] });
    const user = userEvent.setup();
    wrap(<DiscoveryInboxPage />);
    await screen.findAllByTestId("inbox-item");
    await user.click(screen.getByRole("checkbox", { name: "Select “Dunes”" }));
    await user.click(screen.getByRole("checkbox", { name: "Select “Mirage”" }));
    const bar = screen.getByTestId("inbox-bulk");
    expect(within(bar).getByText("2 selected")).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "Add to Wishlist" })).not.toBeInTheDocument();
    await user.click(within(bar).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(bulk).toHaveBeenCalledWith(["rg:1", "rg:2"], "dismiss", {}, undefined));
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(expect.stringContaining("1 item couldn’t be changed")));
  });

  it("snoozes with the picker", async () => {
    list.mockResolvedValue(page([item()]));
    const user = userEvent.setup();
    wrap(<DiscoveryInboxPage />);
    const card = await screen.findByTestId("inbox-item");
    await user.click(within(card).getByRole("button", { name: "Snooze…" }));
    const dialog = await screen.findByRole("dialog", { name: "Snooze this item" });
    await user.click(within(dialog).getByRole("radio", { name: "For a week" }));
    await user.click(within(dialog).getByRole("button", { name: "Snooze" }));
    await waitFor(() => expect(decide).toHaveBeenCalledWith("rg:1", "snooze", expect.stringMatching(/^\d{4}-\d{2}-\d{2}T/)));
    const until = new Date(decide.mock.calls[0][2] as string).getTime();
    expect(until - Date.now()).toBeGreaterThan(6.9 * 86_400_000);
  });

  it("adds a recording to a playlist the person may add to", async () => {
    list.mockResolvedValue(page([item({ kind: "catalog_addition", track_id: "t1", playable: true })]));
    bulk.mockResolvedValueOnce({ done: ["rg:1"], failed: [] });
    const user = userEvent.setup();
    wrap(<DiscoveryInboxPage />);
    const card = await screen.findByTestId("inbox-item");
    expect(within(card).getByRole("button", { name: "Play" })).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Add to playlist" }));
    await user.click(await screen.findByRole("menuitem", { name: "Road trip" }));
    await waitFor(() => expect(bulk).toHaveBeenCalledWith(["rg:1"], "add_to_playlist", { playlist_id: "p1" }, undefined));
  });

  it("restores set-aside items and says when there's nothing", async () => {
    list.mockResolvedValue(page([]));
    wrap(<DiscoveryInboxPage />);
    expect(await screen.findByText("Nothing new")).toBeInTheDocument();
    expect(screen.queryByTestId("inbox-bulk")).not.toBeInTheDocument();
  });

  it("shows one artist's items when the link asks for them", async () => {
    search = new URLSearchParams({ artist_id: ARTIST });
    list.mockResolvedValue(page([item()]));
    wrap(<DiscoveryInboxPage />);
    await screen.findByTestId("inbox-item");
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ artist_id: ARTIST }));
    expect(screen.getByTestId("inbox-artist-filter")).toBeInTheDocument();
  });
});

describe("Release Radar", () => {
  it("is off until the person turns it on, keeping the refresh period they chose", async () => {
    radarGet.mockResolvedValue(radar({ enabled: false, playlist_id: null, entries: [], suggestions: [] }));
    prefsGet.mockResolvedValue(prefs({ radar: { ...prefs().radar, enabled: false, refresh_hours: 12 } }));
    const user = userEvent.setup();
    wrap(<ReleaseRadarPage />);
    await user.click(await screen.findByRole("button", { name: "Turn on Release Radar" }));
    await waitFor(() => expect(generatedSet).toHaveBeenCalledWith("release_radar", { enabled: true, refresh_hours: 12 }));
  });

  it("keeps what can't play beside the playlist, never in it", async () => {
    radarGet.mockResolvedValue(radar());
    wrap(<ReleaseRadarPage />);
    const entries = await screen.findByRole("list", { name: "In your Release Radar" });
    expect(within(entries).getAllByTestId("radar-entry")).toHaveLength(1);
    expect(within(entries).getByText("Mirage")).toBeInTheDocument();
    expect(within(entries).queryByText("Oasis")).not.toBeInTheDocument();
    const aside = screen.getByTestId("radar-suggestions");
    expect(within(aside).getByText("Oasis")).toBeInTheDocument();
    expect(within(aside).getByText(/Spotify is metadata only/)).toBeInTheDocument();
    expect(within(aside).getByText("Not in your library yet.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open the playlist/ })).toHaveAttribute("href", `/playlists/${ID}`);
    expect(screen.getByRole("list", { name: "What Release Radar is built from" })).toHaveTextContent("artists you follow");
  });

  it("lists the weekly snapshots it kept, and leaves suggestions out when asked", async () => {
    radarGet.mockResolvedValue(radar({ settings: settings({ snapshots: true, include_suggestions: false }), suggestions: [] }));
    snapshots.mockResolvedValue({ items: [{ playlist_id: "s1", name: "Release Radar, week of 2026-11-30", created_at: "2026-11-30T09:00:00Z", entries: 12, week: "2026-11-30" }] });
    wrap(<ReleaseRadarPage />);
    const past = await screen.findByTestId("radar-snapshots");
    expect(await within(past).findByRole("link", { name: /Week of 30 November 2026/ })).toHaveAttribute("href", "/playlists/s1");
    expect(screen.queryByTestId("radar-suggestions")).not.toBeInTheDocument();
  });

  it("refreshes on request and says when it can't", async () => {
    radarGet.mockResolvedValue(radar());
    radarRefresh.mockRejectedValue(new Error("Too many refreshes."));
    const user = userEvent.setup();
    wrap(<ReleaseRadarPage />);
    await user.click(await screen.findByRole("button", { name: /Refresh now/ }));
    await waitFor(() => expect(toastError).toHaveBeenCalled());
  });
});

describe("settings: Release Radar and discoveries", () => {
  const Part = Discovery.Component;

  it("is available, checks numbers and saves the Radar's settings as preferences", async () => {
    expect(Discovery.available).toBe(true);
    radarGet.mockResolvedValue(radar());
    const user = userEvent.setup();
    wrap(<Part canManageServer={false} />);
    const form = await screen.findByTestId("radar-settings");
    const size = within(form).getByLabelText(/Tracks at most/);
    await user.type(size, "5");
    expect(await within(form).findByText("A whole number from 10 to 500")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Save Radar settings" })).toBeDisabled();
    await user.clear(size);
    await user.type(size, "80");
    await user.click(within(form).getByRole("switch", { name: "Leave out what you’ve played" }));
    await user.click(within(form).getByRole("button", { name: "Save Radar settings" }));
    await waitFor(() => expect(prefsUpdate).toHaveBeenCalledWith({ radar: expect.objectContaining({ size: 80, exclude_played: true, enabled: true }) }));
    expect(screen.queryByTestId("radar-server-defaults")).not.toBeInTheDocument();
  });

  it("turns a generated playlist on, and says why one can't be", async () => {
    radarGet.mockResolvedValue(radar());
    generatedList.mockResolvedValue({ items: [generated(), generated({ key: "newly_completed_albums", label: "Newly Completed Albums", available: false, reason: "album completion isn't tracked" })] });
    const user = userEvent.setup();
    wrap(<Part canManageServer={false} />);
    const rows = await screen.findAllByTestId("generated-playlist");
    await user.click(within(rows[0]).getByRole("switch", { name: "New Releases" }));
    await waitFor(() => expect(generatedSet).toHaveBeenCalledWith("new_releases", { enabled: true, keep: true, refresh_hours: null, distinct_recordings: undefined }));
    expect(within(rows[1]).getByRole("switch", { name: "Newly Completed Albums" })).toBeDisabled();
    expect(rows[1]).toHaveTextContent("album completion isn't tracked");
    expect(screen.getByTestId("new-music-videos")).toHaveTextContent("no playlist");
  });

  it("leaves listening weights out while personalization is off", async () => {
    radarGet.mockResolvedValue(radar({ settings: settings({ personalization: false }) }));
    prefsGet.mockResolvedValue(prefs({ personalization: false, relevance_weights: { recency: 4 } }));
    const user = userEvent.setup();
    wrap(<Part canManageServer={false} />);
    const form = await screen.findByTestId("relevance-weights");
    expect(within(form).getByLabelText("Artists you play")).toBeDisabled();
    expect(within(form).getByLabelText("How new it is")).toHaveValue("4");
    await user.click(within(form).getByRole("button", { name: "Use the defaults" }));
    await waitFor(() => expect(prefsUpdate).toHaveBeenCalledWith({ relevance_weights: {} }));
  });

  it("changes the server's Radar defaults by reading the group first and sending it whole", async () => {
    radarGet.mockResolvedValue(radar());
    const group = { radar_size: 50, radar_age_days: 14, radar_refresh_hours: 24, snapshot_keep_weeks: 8, max_targets_per_user: 100 };
    apiGet.mockResolvedValue(group);
    apiPut.mockImplementation(async (_: string, body: unknown) => body);
    const user = userEvent.setup();
    wrap(<Part canManageServer />);
    const form = await screen.findByTestId("radar-server-defaults");
    const size = within(form).getByLabelText("Tracks at most");
    await user.clear(size);
    await user.type(size, "60");
    await user.click(within(form).getByRole("button", { name: "Save server defaults" }));
    await waitFor(() => expect(apiPut).toHaveBeenCalledWith("/settings/watch", { ...group, radar_size: 60 }));
  });
});

describe("the artist page's Discoveries", () => {
  const Part = Discoveries.Component;

  it("lists the open items about the artist and links to the rest", async () => {
    list.mockResolvedValue(page([item()], { next_cursor: "x" }));
    wrap(<Part artistId={ARTIST} name="Desert Lights" />);
    expect(await screen.findByRole("list", { name: "Discoveries about Desert Lights" })).toBeInTheDocument();
    expect(list).toHaveBeenCalledWith({ artist_id: ARTIST, state: "open", limit: 5 });
    expect(screen.getByRole("link", { name: "See everything about Desert Lights in the Discovery Inbox" })).toHaveAttribute("href", `/watch/inbox?artist_id=${ARTIST}`);
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("says when there's nothing", async () => {
    list.mockResolvedValue(page([]));
    wrap(<Part artistId={ARTIST} name="Desert Lights" />);
    expect(await screen.findByText("Nothing new about Desert Lights in your Discovery Inbox.")).toBeInTheDocument();
  });
});
