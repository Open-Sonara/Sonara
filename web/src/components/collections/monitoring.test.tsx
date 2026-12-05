import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ArtistMonitoring, CollectionPreferences, MonitoredArtist, Profile, ProfileOptions, UpcomingRelease } from "@/lib/collections/monitoring";
import { PreferencesForm } from "./collection-settings";
import { MONITORING_OFF, MonitorArtistButton } from "./monitor-artist";
import { MonitoredArtists } from "./monitored-artists";
import { UpcomingReleases } from "./monitored-releases";
import { CollectionProfiles } from "./profiles";

let permissions = ["collections.use", "library.view", "library.stream"];
const artist = vi.fn();
const monitorArtist = vi.fn();
const updateArtist = vi.fn();
const listProfiles = vi.fn();
const options = vi.fn();
const createProfile = vi.fn();
const preferences = vi.fn();
const savePreferences = vi.fn();
const monitoredArtists = vi.fn();
const upcoming = vi.fn();

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/collections/artists" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, list: () => Promise.resolve({ folders: [], playlists: [], liked_count: 0 }) } };
});
vi.mock("@/lib/collections/monitoring", async (original) => {
  const actual = await original<typeof import("@/lib/collections/monitoring")>();
  return {
    ...actual,
    monitoringApi: {
      ...actual.monitoringApi,
      artist: (id: string) => artist(id),
      monitorArtist: (id: string, body: unknown) => monitorArtist(id, body),
      updateArtist: (id: string, body: unknown) => updateArtist(id, body),
      preferences: () => preferences(),
      savePreferences: (body: unknown) => savePreferences(body),
      monitoredArtists: (params: unknown) => monitoredArtists(params),
      upcoming: (params: unknown) => upcoming(params),
    },
    profilesApi: { ...actual.profilesApi, list: () => listProfiles(), options: () => options(), create: (body: unknown) => createProfile(body) },
  };
});

const ARTIST = "0193a2b4-0000-7000-8000-0000000000a1";

function setting<T>(value: T, source: "artist" | "profile" | "library" | "server" | "mode" = "server", limited: string | null = null) {
  return { value, source, limited };
}

function monitoring(over: Partial<ArtistMonitoring> = {}): ArtistMonitoring {
  return {
    artist_id: ARTIST,
    name: "Nova Lines",
    followed: true,
    followed_artist_id: "f1",
    monitored: true,
    paused: false,
    monitoring_started_at: "2026-11-01T10:00:00Z",
    collection_id: "0193a2b4-0000-7000-8000-0000000000c1",
    profile: { id: "p1", name: "Album Collector", official_key: "album_collector", needs_review: false },
    settings: {
      mode: setting("full", "artist"),
      release_types: setting(["album", "ep"], "library"),
      existing: setting(true, "mode"),
      future: setting(true, "mode"),
      alternatives: setting(false, "mode"),
      videos: setting(false, "mode"),
      acquisition_mode: setting("ask", "profile", "auto_acquire_disabled"),
      notify: setting(true, "server"),
      refresh_interval_hours: setting(168, "server"),
    },
    overrides: { mode: "full" },
    catalog: { identities: [{ provider: "musicbrainz", external_id: "mbid", state: "ok", fetched_at: "2026-12-01T10:00:00Z", next_refresh_at: null, last_error: null, failures: 0 }], refreshed_at: "2026-12-01T10:00:00Z", release_groups: 12, upcoming: 1, can_refresh: true },
    server: { monitoring_enabled: true, max_monitored_artists_per_user: 50, monitored_artists: 3 },
    ...over,
  };
}

function profile(over: Partial<Profile> = {}): Profile {
  return { id: "p1", name: "Album Collector", description: null, scope: "system", origin: "official", official_key: "album_collector", official: true, needs_review: false, reviewed_at: null, editable: false, settings: { mode: "studio" }, used_by: { artists: 1, collections: 0 }, created_at: "", updated_at: "", ...over };
}

const OPTIONS: ProfileOptions = {
  modes: [],
  release_types: ["album", "ep"],
  presets: [{ key: "karaoke", label: "Karaoke" }],
  fields: [],
  events: [{ key: "new_release", label: "New releases" }],
  preferred_editions: ["original", "standard"],
  versions: [{ slug: "nightcore", name: "Nightcore" }],
  limits: { max_acquisitions_per_week: 40, max_storage_gb: 25, min_confidence: 0.9, refresh_interval_hours: 168, max_versions_per_composition: 3 },
};

function prefs(over: Partial<CollectionPreferences> = {}): CollectionPreferences {
  return {
    digest_frequency: null,
    effective_digest_frequency: "daily",
    events: [
      { key: "new_release", label: "New releases", enabled: true },
      { key: "album_completed", label: "Albums completed", enabled: true },
    ],
    defaults: {},
    default_profile_id: null,
    enrollment: { enabled: false, favorites: false, min_plays: null, playlist_ids: [], min_albums: null, genres: [], mode: null, profile_id: null },
    server: {
      enabled: true,
      monitoring_enabled: true,
      enrollment_enabled: false,
      auto_acquire_enabled: false,
      digest_frequency: "daily",
      refresh_interval_hours: 168,
      max_collections_per_user: 200,
      max_monitored_artists_per_user: 50,
      max_monitored_releases_per_user: 200,
      max_auto_acquisitions_per_user_day: 10,
      max_auto_acquisitions_per_user_week: 40,
      max_storage_gb: 25,
      monitoring_defaults: { mode: "full", release_types: ["album", "ep"], alternatives: false, videos: false, acquisition_mode: "disabled", notify: true },
    },
    usage: { collections: 2, monitored_artists: 3, monitored_releases: 0 },
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["collections.use", "library.view", "library.stream"];
  vi.clearAllMocks();
  listProfiles.mockResolvedValue({ items: [profile()] });
  options.mockResolvedValue(OPTIONS);
  preferences.mockResolvedValue(prefs());
});

describe("Monitor button on an artist page", () => {
  it("isn't shown without collections.use", async () => {
    permissions = ["library.view"];
    wrap(<MonitorArtistButton artistId={ARTIST} name="Nova Lines" />);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("monitor-artist")).not.toBeInTheDocument();
    expect(artist).not.toHaveBeenCalled();
  });

  it("shows where every setting comes from and sends only what changed", async () => {
    artist.mockResolvedValue(monitoring());
    updateArtist.mockResolvedValue(monitoring());
    wrap(<MonitorArtistButton artistId={ARTIST} name="Nova Lines" />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Monitoring/ }));
    const dialog = await screen.findByTestId("monitor-artist-dialog");
    expect(within(dialog).getByText(/Set for this artist/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Your library default/)).toBeInTheDocument();
    expect(within(dialog).getByText(/From profile Album Collector\. Lowered to Ask for approval: automatic acquisition is off/)).toBeInTheDocument();
    expect(within(dialog).getAllByText(/From the mode/).length).toBeGreaterThanOrEqual(4);
    expect(within(dialog).getByText("3 of 50 monitored artists")).toBeInTheDocument();
    expect(within(dialog).getByTestId("monitor-catalog")).toHaveTextContent("12 releases known · 1 announced");
    // Nothing changed yet: nothing to save
    expect(within(dialog).getByTestId("monitor-save")).toBeDisabled();
    await user.click(within(dialog).getByRole("switch", { name: "Alternative recordings" }));
    expect(within(dialog).getByTestId("monitor-becomes-custom")).toHaveTextContent("so Sonara saves the mode as Custom");
    await user.click(within(dialog).getByTestId("monitor-save"));
    await waitFor(() => expect(updateArtist).toHaveBeenCalledWith(ARTIST, { alternatives: true }));
  });

  it("returns an artist setting to its inherited value", async () => {
    artist.mockResolvedValue(monitoring());
    updateArtist.mockResolvedValue(monitoring());
    wrap(<MonitorArtistButton artistId={ARTIST} name="Nova Lines" />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Monitoring/ }));
    const dialog = await screen.findByTestId("monitor-artist-dialog");
    await user.click(within(dialog).getByRole("button", { name: "Use the inherited value" }));
    await user.click(within(dialog).getByTestId("monitor-save"));
    await waitFor(() => expect(updateArtist).toHaveBeenCalledWith(ARTIST, { mode: null }));
  });

  it("explains when monitoring is off on the server instead of offering controls", async () => {
    artist.mockResolvedValue(monitoring({ monitored: false, server: { monitoring_enabled: false, max_monitored_artists_per_user: 50, monitored_artists: 0 }, catalog: { identities: [], refreshed_at: null, release_groups: 0, upcoming: 0, can_refresh: false } }));
    wrap(<MonitorArtistButton artistId={ARTIST} name="Nova Lines" />);
    const button = await screen.findByTestId("monitor-artist");
    expect(button).toHaveAccessibleDescription(MONITORING_OFF);
    const user = userEvent.setup();
    await user.click(button);
    const dialog = await screen.findByTestId("monitor-artist-dialog");
    expect(within(dialog).getByTestId("monitoring-off")).toHaveTextContent(MONITORING_OFF);
    expect(within(dialog).queryByTestId("monitor-save")).not.toBeInTheDocument();
    expect(within(dialog).queryByTestId("monitor-mode")).not.toBeInTheDocument();
    expect(within(dialog).getByTestId("monitor-catalog")).toHaveTextContent("doesn’t know this artist on a catalog service yet");
    expect(within(dialog).queryByTestId("monitor-refresh")).not.toBeInTheDocument();
  });

  it("monitors a new artist with the mode it shows", async () => {
    artist.mockResolvedValue(monitoring({ monitored: false, profile: null, settings: { ...monitoring().settings, mode: setting("disabled", "artist") } }));
    monitorArtist.mockResolvedValue(monitoring());
    wrap(<MonitorArtistButton artistId={ARTIST} name="Nova Lines" />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /^Monitor$/ }));
    const dialog = await screen.findByTestId("monitor-artist-dialog");
    await user.click(within(dialog).getByTestId("monitor-save"));
    await waitFor(() => expect(monitorArtist).toHaveBeenCalledWith(ARTIST, { mode: "full" }));
  });
});

describe("Collections pages", () => {
  it("lists monitored artists with their state", async () => {
    const row: MonitoredArtist = {
      followed_artist_id: "f1", artist_id: ARTIST, name: "Nova Lines", artwork_url: null, mode: "studio", acquisition_mode: "suggest", release_types: ["album"], existing: true, future: true, alternatives: false, videos: false, notify: true,
      profile: { id: "p1", name: "Album Collector" }, collection_id: "c1", completion: 75, eligible: 20, satisfied: 15, monitoring_started_at: null, paused: true, refreshed_at: null, next_refresh_at: null, catalog_state: "error",
    }; // prettier-ignore
    monitoredArtists.mockResolvedValue({ items: [row], next_cursor: null });
    wrap(<MonitoredArtists />);
    const item = await screen.findByTestId("monitored-artist");
    expect(within(item).getByRole("link", { name: "Nova Lines" })).toHaveAttribute("href", `/artists/${ARTIST}`);
    expect(within(item).getByText(/Studio albums · Profile Album Collector · Acquisition: Suggest only/)).toBeInTheDocument();
    expect(within(item).getByText("Paused")).toBeInTheDocument();
    expect(within(item).getByText("The last catalog check failed")).toBeInTheDocument();
    expect(within(item).getByTestId("monitored-artist-completion")).toHaveTextContent("75 %");
    expect(within(item).getByRole("button", { name: "Stop monitoring Nova Lines" })).toBeInTheDocument();
    expect(await screen.findByText("3 of 50 monitored artists")).toBeInTheDocument();
  });

  it("says when monitoring is off and how to start", async () => {
    monitoredArtists.mockResolvedValue({ items: [], next_cursor: null });
    preferences.mockResolvedValue(prefs({ server: { ...prefs().server, monitoring_enabled: false } }));
    wrap(<MonitoredArtists />);
    expect(await screen.findByText("No monitored artists yet")).toBeInTheDocument();
    expect(await screen.findByText(/Monitoring is turned off on this server/)).toBeInTheDocument();
  });

  it("labels upcoming releases as announcements, never available", async () => {
    const release: UpcomingRelease = { release_group_id: "g1", title: "Night Drive", artist_id: ARTIST, artist_name: "Nova Lines", release_type: "album", secondary_types: [], release_date: "2027-03", date_precision: "month", artwork_url: null, editions: 1, provider: "musicbrainz", announced: true };
    upcoming.mockResolvedValue({ items: [release], next_cursor: null });
    wrap(<UpcomingReleases />);
    const item = await screen.findByTestId("upcoming-release");
    expect(within(item).getByText("Announced")).toBeInTheDocument();
    expect(within(item).getByText("Not available yet")).toBeInTheDocument();
    expect(within(item).getByTestId("upcoming-date")).toHaveTextContent("Expected in March 2027");
  });
});

describe("Collection profiles", () => {
  it("lists official profiles read-only and checks a new profile before creating it", async () => {
    createProfile.mockResolvedValue(profile({ id: "p2", name: "Mine", official: false, scope: "personal", editable: true }));
    wrap(<CollectionProfiles />);
    const row = await screen.findByTestId("profile-row");
    expect(within(row).getByText("Official")).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: /^Edit/ })).not.toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: /^Delete/ })).not.toBeInTheDocument();
    expect(within(row).getByRole("button", { name: /^Duplicate/ })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getAllByRole("button", { name: /New profile/ })[0]);
    const form = await screen.findByTestId("profile-form");
    await user.click(within(form).getByTestId("profile-save"));
    expect(await within(form).findByText("Enter a name.")).toBeInTheDocument();
    await user.type(within(form).getByTestId("profile-name"), "Weekend picks");
    await user.type(within(form).getByLabelText(/Acquisitions a week/), "90");
    await user.click(within(form).getByTestId("profile-save"));
    expect(await within(form).findByText("The server allows at most 40 a week.")).toBeInTheDocument();
    expect(createProfile).not.toHaveBeenCalled();
    await user.clear(within(form).getByLabelText(/Acquisitions a week/));
    await user.type(within(form).getByLabelText(/Acquisitions a week/), "10");
    await user.click(within(form).getByLabelText("Karaoke"));
    await user.click(within(form).getByTestId("profile-save"));
    await waitFor(() => expect(createProfile).toHaveBeenCalledWith({ name: "Weekend picks", description: null, scope: "personal", settings: { max_acquisitions_per_week: 10, exclusions: { presets: ["karaoke"] } } }));
  });

  it("offers verified lossless and a Sonara Quality profile (Phase 36)", async () => {
    wrap(<CollectionProfiles />);
    await screen.findByTestId("profile-row");
    const user = userEvent.setup();
    await user.click(screen.getAllByRole("button", { name: /New profile/ })[0]);
    const form = await screen.findByTestId("profile-form");
    expect(within(form).getByLabelText(/Prefer verified lossless recordings/)).toBeEnabled();
    expect(within(form).getByText(/only once Sonara Quality’s analysis verified it/)).toBeInTheDocument();
    expect(within(form).queryByText(/future phase/)).not.toBeInTheDocument();
    expect(within(form).queryByLabelText(/Keep different masterings/)).not.toBeInTheDocument();
    expect(within(form).getByTestId("profile-quality-profile")).toBeInTheDocument();
  });
});

describe("Collection profiles: Sonara Watch's notification kinds and playlist behaviour", () => {
  it("edits Watch's kinds beside Collections' without either group deleting the other's", async () => {
    const watch = {
      action_types: [],
      actions: [],
      video_policies: [],
      video_kinds: [],
      collaboration_roles: [],
      playlist_behaviours: ["notify", "import", "wishlist", "acquire", "sync", "discovery_playlist"],
      notify_events: ["release_announced", "music_video"],
      defaults: { actions: {}, reminders: true, reminder_offsets: [], video_policy: "notify", video_kinds: [], collaboration_roles: [], regions: [], refresh_priority: 0, playlist_behaviour: ["notify"] },
    } as unknown as NonNullable<ProfileOptions["watch"]>;
    options.mockResolvedValue({ ...OPTIONS, watch });
    createProfile.mockResolvedValue(profile({ id: "p2", name: "Mine", official: false, scope: "personal", editable: true }));
    wrap(<CollectionProfiles />);
    await screen.findByTestId("profile-row");
    const user = userEvent.setup();
    await user.click(screen.getAllByRole("button", { name: /New profile/ })[0]);
    const form = await screen.findByTestId("profile-form");
    await user.type(within(form).getByTestId("profile-name"), "Quiet videos");
    const watchKinds = within(form).getByTestId("profile-watch-events");
    await user.click(within(watchKinds).getByLabelText("Music videos"));
    // Changing a Collections kind (off, then on again) keeps the Watch kind that's off.
    await user.click(within(form).getByLabelText("New releases"));
    await user.click(within(form).getByLabelText("New releases"));
    await user.click(within(within(form).getByTestId("profile-playlist-behaviour")).getByLabelText("Tell me what changes"));
    await user.click(within(form).getByTestId("profile-save"));
    await waitFor(() =>
      expect(createProfile).toHaveBeenCalledWith(expect.objectContaining({ name: "Quiet videos", settings: expect.objectContaining({ events: { music_video: false }, playlist_behaviour: ["notify"] }) })),
    );
  });
});

describe("Collections preferences", () => {
  it("saves event choices and explains enrollment that's off on the server", async () => {
    savePreferences.mockResolvedValue(prefs());
    wrap(<PreferencesForm preferences={prefs()} />);
    expect(screen.getByTestId("enrollment-off")).toHaveTextContent("Automatic monitoring is turned off on this server.");
    expect(screen.getByRole("switch", { name: "Monitor artists automatically" })).toBeDisabled();
    expect(screen.getByTestId("preferences-save")).toBeDisabled();
    const user = userEvent.setup();
    await user.click(within(screen.getByTestId("preferences-events")).getByLabelText("Albums completed"));
    await user.click(screen.getByTestId("preferences-save"));
    await waitFor(() =>
      expect(savePreferences).toHaveBeenCalledWith(expect.objectContaining({ digest_frequency: null, events: { new_release: true, album_completed: false }, default_profile_id: null })),
    );
  });

  it("checks enrollment numbers before saving", async () => {
    wrap(<PreferencesForm preferences={prefs({ enrollment: { ...prefs().enrollment, enabled: true }, server: { ...prefs().server, enrollment_enabled: true } })} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/When the library has at least/), "1");
    await user.click(screen.getByTestId("preferences-save"));
    expect(await screen.findByText("Enter a whole number from 2 to 100.")).toBeInTheDocument();
    expect(savePreferences).not.toHaveBeenCalled();
  });
});
