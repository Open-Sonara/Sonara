import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { changeSummary, channelPolicy, describeChange, kindsSummary, looksLikeChannel, type PlaylistChange, type WatchedPlaylist, type WatchVideo } from "@/lib/watch/media";
import { BUILT } from "@/lib/watch/built/media";
import type { TargetView } from "@/lib/watch/types";
import { Media } from "../settings/media";
import { ExternalPlaylistsPage } from "./playlists-page";
import { MusicVideosPage } from "./videos-page";

let permissions: string[] = [];
const listVideos = vi.fn();
const act = vi.fn();
const listChannels = vi.fn();
const createChannel = vi.fn();
const removeChannel = vi.fn();
const listPlaylists = vi.fn();
const updatePlaylist = vi.fn();
const listChanges = vi.fn();
const getSettings = vi.fn();
const saveMedia = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  const playlists = [
    { id: "own-1", name: "Road trip", kind: "custom", is_owner: true },
    { id: "smart-1", name: "Smart mix", kind: "smart", is_owner: true },
    { id: "theirs-1", name: "Someone else’s", kind: "custom", is_owner: false },
  ];
  return { ...actual, playlistsApi: { ...actual.playlistsApi, list: () => Promise.resolve({ folders: [], liked_count: 0, playlists }) } };
});
vi.mock("@/lib/watch/media", async (original) => {
  const actual = await original<typeof import("@/lib/watch/media")>();
  return {
    ...actual,
    videosApi: { list: (params: unknown) => listVideos(params), act: (id: string, action: string, params?: unknown) => act(id, action, params) },
    channelsApi: { list: () => listChannels(), create: (body: unknown) => createChannel(body), remove: (id: string) => removeChannel(id) },
    externalPlaylistsApi: {
      list: (cursor?: unknown) => listPlaylists(cursor),
      update: (id: string, changes: unknown) => updatePlaylist(id, changes),
      changes: (id: string, cursor?: unknown) => listChanges(id, cursor),
    },
    watchSettingsApi: { get: () => getSettings(), saveMedia: (values: unknown) => saveMedia(values) },
  };
});

function renderWith(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function video(over: Partial<WatchVideo> = {}): WatchVideo {
  return {
    id: "v1",
    title: "Kestrel - Low Tide (Official Video)",
    channel: "Kestrel",
    kind: "official",
    duration: null,
    discovered_at: new Date().toISOString(),
    dated_by: "discovery",
    artist_id: null,
    track_ids: ["t1"],
    link_statuses: { t1: "confirmed" },
    policy: "notify",
    state: "notified",
    source: "youtube",
    origin: "channel",
    target_id: "c1",
    message: null,
    url: "https://www.youtube.com/watch?v=offic1al001",
    actions: ["view_source", "wishlist", "acquire", "dismiss"],
    ...over,
  };
}

function channel(over: Partial<TargetView> = {}): TargetView {
  return {
    id: "c1",
    kind: "channel",
    name: "Kestrel",
    reference: { provider: "youtube", kind: "channel", external_id: "UCkestrelkestrelkestrel1" },
    module_type: null,
    state: "active",
    paused_reason: null,
    monitoring: "future",
    acquisition_mode: "disabled",
    profile_id: null,
    filters: { policy: "notify", kinds: ["official", "lyric"] },
    overrides: {},
    priority: 0,
    origin: "user",
    artist_id: null,
    composition_id: null,
    created_at: "2026-12-01T10:00:00Z",
    paused_at: null,
    last_matched_at: null,
    last_checked_at: null,
    next_check_at: null,
    last_error: null,
    matches: null,
    ...over,
  };
}

function playlist(over: Partial<WatchedPlaylist> = {}): WatchedPlaylist {
  return {
    subscription_id: "s1",
    name: "Road Trip",
    provider: "deezer",
    source_url: "https://www.deezer.com/playlist/908622995",
    entries: 3,
    mode: "sync",
    enabled: true,
    notify_changes: false,
    acquisition_mode: "none",
    acquisition_origin: "subscription",
    removal_policy: "unlink",
    playlist_id: "mirror-1",
    playlist_name: "Road Trip",
    syncs_into_own_playlist: false,
    discovery_playlist_id: null,
    discovery_playlist_name: null,
    last_synced_at: "2026-12-04T10:00:00Z",
    last_changes: { added: 2, removed: 1 },
    last_error: null,
    available: true,
    limits: "Public Deezer playlists only. Metadata only: missing songs are looked for on YouTube.",
    behaviours: ["import"],
    ...over,
  };
}

beforeEach(() => {
  permissions = ["library.stream"];
  listVideos.mockResolvedValue({ items: [video()], next_cursor: null });
  act.mockResolvedValue(video({ state: "dismissed" }));
  listChannels.mockResolvedValue({ items: [channel()], next_cursor: null });
  createChannel.mockResolvedValue(channel({ id: "c2", name: "Nova Lines" }));
  removeChannel.mockResolvedValue(undefined);
  listPlaylists.mockResolvedValue({ items: [playlist()], next_cursor: null });
  updatePlaylist.mockResolvedValue(playlist({ notify_changes: true }));
  listChanges.mockResolvedValue({ items: [], next_cursor: null });
  getSettings.mockResolvedValue({ channel_feeds_enabled: true, max_channels_per_user: 25, radar_size: 50 });
  saveMedia.mockResolvedValue({});
});

describe("Watch media helpers", () => {
  it("say what changed in the server's words", () => {
    expect(changeSummary({ added: 2, removed: 1, reordered: 0, replaced: 1 })).toBe("2 added, 1 removed, 1 replaced");
    expect(changeSummary({ newly_available: 1, metadata_changed: 2 })).toBe("1 available again, 2 edited");
    expect(changeSummary({})).toBe("");
    expect(describeChange({ kind: "replaced", title: "Paper Boats", old_title: "Low Tide", artist: "Aurora Fields" })).toBe("“Low Tide” replaced by “Paper Boats” by Aurora Fields");
    expect(describeChange({ kind: "metadata_changed", field: "playlist_title", title: "Fresh Finds Weekly", old_title: "Fresh Finds" })).toBe("Playlist renamed from “Fresh Finds” to “Fresh Finds Weekly”");
    expect(describeChange({ kind: "added", title: "Afterglow", artist: "Nova Lines" })).toBe("Added “Afterglow” by Nova Lines");
    expect(describeChange({ kind: "reordered", count: 3 })).toBe("3 moved");
  });

  it("recognize channel links and describe a channel's filters", () => {
    for (const ok of ["https://www.youtube.com/@kestrel", "https://youtube.com/channel/UCkestrelkestrelkestrel1", "UCkestrelkestrelkestrel1", "https://m.youtube.com/c/Kestrel"]) {
      expect(looksLikeChannel(ok)).toBe(true);
    }
    for (const bad of ["https://www.youtube.com/watch?v=abcdefghijk", "https://example.com/@kestrel", "kestrel", "https://www.youtube.com/playlist?list=PL1"]) {
      expect(looksLikeChannel(bad)).toBe(false);
    }
    expect(kindsSummary([])).toBe("Any kind");
    expect(kindsSummary(["official", "lyric", "karaoke"])).toBe("Official video, lyric video");
    expect(channelPolicy({ filters: { policy: "acquire" } })).toBe("acquire");
    expect(channelPolicy({ filters: { policy: "everything" } })).toBeNull();
  });

  it("list both pages in the Watch center", () => {
    expect([...BUILT].sort()).toEqual(["playlists", "videos"]);
  });
});

describe("Music videos", () => {
  it("lists discovered videos by discovery date with their kind and state, and acts on them", async () => {
    renderWith(<MusicVideosPage />);
    const row = await screen.findByTestId("watch-video");
    expect(within(row).getByRole("link", { name: /Kestrel - Low Tide \(Official Video\)/ })).toHaveAttribute("href", "https://www.youtube.com/watch?v=offic1al001");
    expect(within(row).getByText("Official video")).toBeInTheDocument();
    expect(within(row).getByText("Notified")).toBeInTheDocument();
    expect(within(row).getByText("The video of a song in your library")).toBeInTheDocument();
    expect(within(row).getByText(/dated by when Sonara found it/)).toBeInTheDocument();
    expect(listVideos).toHaveBeenCalledWith({ kind: undefined, state: undefined, limit: 30, cursor: null });
    // channels are monitoring targets: not for someone without collections.use
    expect(screen.queryByRole("heading", { name: "Watched channels" })).not.toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Dismiss: Kestrel - Low Tide (Official Video)" }));
    await waitFor(() => expect(act).toHaveBeenCalledWith("v1", "dismiss", undefined));
  });

  it("says plainly when nothing was found yet", async () => {
    listVideos.mockResolvedValue({ items: [], next_cursor: null });
    renderWith(<MusicVideosPage />);
    expect(await screen.findByText("No music videos here yet")).toBeInTheDocument();
  });

  it("lists watched channels and watches another with its filters", async () => {
    permissions = ["library.stream", "collections.use"];
    renderWith(<MusicVideosPage />);
    const row = await screen.findByTestId("watched-channel");
    expect(within(row).getByText("Kestrel")).toBeInTheDocument();
    expect(within(row).getByText("· Tell me")).toBeInTheDocument();
    expect(within(row).getByText("· Official video, lyric video")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "YouTube channel" })).toHaveAttribute("href", "https://www.youtube.com/channel/UCkestrelkestrelkestrel1");

    await userEvent.click(screen.getByRole("button", { name: "Watch a channel" }));
    const form = screen.getByRole("form", { name: "Watch a channel" });
    expect(within(form).getByText(/latest uploads only, about 15/)).toBeInTheDocument();
    await userEvent.type(within(form).getByRole("textbox", { name: "Channel link" }), "kestrel");
    await userEvent.click(within(form).getByRole("button", { name: "Watch channel" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("Paste a YouTube channel link");
    expect(createChannel).not.toHaveBeenCalled();

    const input = within(form).getByRole("textbox", { name: "Channel link" });
    await userEvent.clear(input);
    await userEvent.click(input);
    await userEvent.paste("https://www.youtube.com/@novalines");
    await userEvent.click(within(form).getByRole("checkbox", { name: "Lyric video" }));
    await userEvent.click(within(form).getByRole("checkbox", { name: "Interviews" }));
    await userEvent.click(within(form).getByRole("button", { name: "Watch channel" }));
    await waitFor(() =>
      expect(createChannel).toHaveBeenCalledWith({
        channel_url: "https://www.youtube.com/@novalines",
        filters: { policy: "notify", exclude: ["short", "promo", "teaser", "reaction"], kinds: ["lyric"] },
      }),
    );
  });

  it("says when watching channels isn't available on this server", async () => {
    permissions = ["library.stream", "collections.use"];
    listChannels.mockRejectedValue(new ApiError({ status: 501, code: "not_supported", message: "Monitoring targets aren’t available yet." }));
    renderWith(<MusicVideosPage />);
    expect(await screen.findByText("Watching channels isn’t available on this server yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Watch a channel" })).not.toBeInTheDocument();
  });
});

describe("External playlists", () => {
  it("needs the import permission", () => {
    renderWith(<ExternalPlaylistsPage />);
    expect(screen.getByText("External playlists need another permission")).toBeInTheDocument();
    expect(listPlaylists).not.toHaveBeenCalled();
  });

  it("says how many playlists Watch acts on against the limit", async () => {
    permissions = ["library.stream", "imports.create"];
    listPlaylists.mockResolvedValue({ items: [playlist({ notify_changes: true })], next_cursor: null, watched: { count: 1, maximum: 1 } });
    renderWith(<ExternalPlaylistsPage />);
    const usage = await screen.findByTestId("watch-playlists-usage");
    expect(usage).toHaveTextContent("Watch acts on 1 of at most 1 playlists");
    expect(usage).toHaveTextContent("You’re at the limit");
  });

  it("shows each playlist with what its provider allows, and changes its behaviour", async () => {
    permissions = ["library.stream", "imports.create"];
    listPlaylists.mockResolvedValue({ items: [playlist({ available: false, last_error: "Deezer has no public playlist with this link any more." })], next_cursor: null });
    renderWith(<ExternalPlaylistsPage />);
    const card = await screen.findByTestId("watched-playlist");
    expect(within(card).getByRole("heading", { name: "Road Trip" })).toBeInTheDocument();
    expect(within(card).getByText("Deezer")).toBeInTheDocument();
    expect(within(card).getByText(/Public Deezer playlists only/)).toBeInTheDocument();
    expect(within(card).getByText("Not available at the source")).toBeInTheDocument();
    expect(within(card).getByText("· last sync: 2 added, 1 removed")).toBeInTheDocument();
    await userEvent.click(within(card).getByRole("switch", { name: "Tell me what changes" }));
    await waitFor(() => expect(updatePlaylist).toHaveBeenCalledWith("s1", { notify_changes: true }));
    await userEvent.click(within(card).getByRole("switch", { name: "Keep a playlist of new finds" }));
    await waitFor(() => expect(updatePlaylist).toHaveBeenCalledWith("s1", { discovery_playlist: true }));
  });

  it("shows each sync's changes, and a playlist gone at the source", async () => {
    permissions = ["library.stream", "imports.create"];
    const runs: PlaylistChange[] = [
      {
        run_id: "r2",
        at: "2026-12-05T10:00:00Z",
        counts: { added: 0, removed: 0, reordered: 0, newly_available: 0, metadata_changed: 0, replaced: 0 },
        items: [],
        state: "failed",
        trigger: "scheduled",
        error: "Deezer has no public playlist with this link any more.",
        availability: "unavailable",
      },
      {
        run_id: "r1",
        at: "2026-12-04T10:00:00Z",
        counts: { added: 1, removed: 1, reordered: 0, newly_available: 0, metadata_changed: 0, replaced: 1 },
        items: [
          { kind: "added", title: "Paper Boats", artist: "Aurora Fields", entry_id: "e4", position: 1 },
          { kind: "removed", title: "Afterglow", artist: "Nova Lines", entry_id: "e2", position: 1 },
          { kind: "replaced", title: "Paper Boats", old_title: "Afterglow", artist: "Aurora Fields", entry_id: "e4", position: 1 },
        ],
        state: "completed",
        trigger: "manual",
        error: null,
        availability: null,
      },
    ];
    listChanges.mockResolvedValue({ items: runs, next_cursor: null });
    renderWith(<ExternalPlaylistsPage />);
    const card = await screen.findByTestId("watched-playlist");
    await userEvent.click(within(card).getByRole("button", { name: "Show the change history" }));
    const history = await within(card).findByRole("list", { name: "Change history" });
    const items = within(history).getAllByTestId("playlist-change");
    expect(items[0]).toHaveTextContent("The source no longer lists this playlist (private or deleted)");
    expect(items[1]).toHaveTextContent("1 added, 1 removed, 1 replaced");
    expect(within(items[1]).getByText("“Afterglow” replaced by “Paper Boats” by Aurora Fields")).toBeInTheDocument();
    expect(listChanges).toHaveBeenCalledWith("s1", null);
  });
});

describe("Watch settings: music videos and external playlists", () => {
  it("is available; managers turn channel feeds off and set the caps (keeping the rest of the group)", async () => {
    expect(Media.available).toBe(true);
    const Part = Media.Component;
    renderWith(<Part canManageServer />);
    const form = await screen.findByRole("form", { name: "Video channels and external playlists on this server" });
    await userEvent.click(within(form).getByRole("switch", { name: "Read video channels’ feeds" }));
    const cap = within(form).getByRole("textbox", { name: "Channels each person may watch" });
    await userEvent.clear(cap);
    await userEvent.type(cap, "10");
    const playlists = within(form).getByRole("textbox", { name: "External playlists each person may watch" });
    await userEvent.clear(playlists);
    await userEvent.type(playlists, "1001");
    expect(within(form).getByText("A whole number from 0 to 1000.")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.clear(playlists);
    await userEvent.type(playlists, "3");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveMedia).toHaveBeenCalledWith({ channel_feeds_enabled: false, max_channels_per_user: 10, max_monitored_playlists_per_user: 3 }));
  });

  it("only points to the pages for everyone else", () => {
    const Part = Media.Component;
    renderWith(<Part canManageServer={false} />);
    expect(screen.getByRole("link", { name: "Music videos" })).toHaveAttribute("href", "/watch/videos");
    expect(screen.getByRole("link", { name: "External playlists" })).toHaveAttribute("href", "/watch/playlists");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(getSettings).not.toHaveBeenCalled();
  });
});
