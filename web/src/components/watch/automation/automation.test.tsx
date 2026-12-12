import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { RewindReport } from "@/lib/api/types";
import type { Profile } from "@/lib/collections/monitoring";
import { Automation } from "../settings/automation";
import { WatchProfilesPage } from "./profiles-page";
import { RewindWatchInsights } from "./rewind-watch";

let permissions = ["collections.use", "library.view", "library.stream"];
const api = {
  list: vi.fn(),
  options: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  prefs: vi.fn(),
  setPrefs: vi.fn(),
  effective: vi.fn(),
  copy: vi.fn(),
  removeData: vi.fn(),
};

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/watch/profiles", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", display_name: "Me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/collections/monitoring", async (original) => {
  const actual = await original<typeof import("@/lib/collections/monitoring")>();
  return {
    ...actual,
    profilesApi: {
      ...actual.profilesApi,
      list: () => api.list(),
      options: () => api.options(),
      update: (id: string, body: unknown) => api.update(id, body),
      remove: (id: string) => api.remove(id),
    },
  };
});
vi.mock("@/lib/watch/api", async (original) => {
  const actual = await original<typeof import("@/lib/watch/api")>();
  return { ...actual, watchPreferencesApi: { get: () => api.prefs(), update: (b: unknown) => api.setPrefs(b) } };
});
vi.mock("@/lib/watch/automation", async (original) => {
  const actual = await original<typeof import("@/lib/watch/automation")>();
  return {
    ...actual,
    watchProfilesApi: { effective: () => api.effective(), copy: (id: string) => api.copy(id) },
    watchDataApi: { ...actual.watchDataApi, remove: (scope: string) => api.removeData(scope) },
  };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function profile(over: Partial<Profile>): Profile {
  return {
    id: "p", name: "P", description: null, scope: "personal", origin: "user", official_key: null, official: false, needs_review: false, reviewed_at: null, editable: true,
    settings: {}, used_by: { artists: 0, collections: 0 }, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", ...over,
  };
}

const releaseDay = profile({
  id: "o1",
  name: "Release Day Collector",
  scope: "system",
  origin: "official",
  official: true,
  official_key: "release_day_collector",
  editable: false,
  settings: { mode: "future", acquisition_mode: "auto", actions: { album: "auto", older_release: "notify" }, reminders: true, reminder_offsets: [1, 0] },
});

const options = {
  limits: { max_acquisitions_per_week: 40, max_storage_gb: 0, min_confidence: 0.85, refresh_interval_hours: 24, max_versions_per_composition: 10, auto_acquire_enabled: false },
  modes: ["future", "full"],
  acquisition_modes: ["disabled", "suggest", "wishlist", "ask", "auto"],
  release_types: ["album", "ep", "single"],
  versions: [],
  presets: [],
  events: [],
  watch: {
    action_types: ["default", "album", "ep", "single", "older_release", "remix"],
    actions: ["auto", "ask", "wishlist", "notify", "ignore"],
    video_policies: ["notify", "external", "wishlist"],
    video_kinds: ["official", "live"],
    collaboration_roles: ["featured"],
    playlist_behaviours: [],
    notify_events: [],
    defaults: { actions: {}, reminders: true, reminder_offsets: [1, 0], video_policy: "notify", video_kinds: [], collaboration_roles: [], regions: [], refresh_priority: 0, playlist_behaviour: [] },
  },
};

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = ["collections.use", "library.view", "library.stream"];
  for (const fn of Object.values(api)) fn.mockReset();
  api.prefs.mockResolvedValue({ default_profile_id: null });
  api.options.mockResolvedValue(options);
  api.effective.mockResolvedValue({
    subject: null,
    profile_id: null,
    limits: {},
    chain: [
      { level: "default_profile", profile_id: null, name: null, applied: false },
      { level: "library", profile_id: null, name: null, applied: true },
      { level: "server", profile_id: null, name: null, applied: true },
    ],
    settings: { acquisition_mode: { value: "wishlist", source: "library", limited: "acquisition_permission" }, reminder_offsets: { value: [1, 0], source: "server" } },
  });
});

describe("monitoring profiles page", () => {
  it("lists official, yours and shared; copying an official one opens the copy to edit", async () => {
    const mine = profile({ id: "m1", name: "My nightcore" });
    const shared = profile({ id: "s1", name: "Household", scope: "system" });
    api.list.mockResolvedValue({ items: [releaseDay, mine, shared] });
    const copy = profile({ id: "c1", name: "Release Day Collector (copy)", settings: releaseDay.settings });
    api.copy.mockResolvedValue(copy);
    api.update.mockImplementation((_id: string, body: { name: string; settings: Record<string, unknown> }) => Promise.resolve({ ...copy, ...body }));
    const user = userEvent.setup();
    wrap(<WatchProfilesPage />);

    const official = await screen.findByTestId("watch-profiles-official");
    const row = within(official).getByTestId("watch-profile-row");
    expect(row).toHaveAttribute("data-official-key", "release_day_collector");
    expect(row).toHaveTextContent("Albums: Acquire automatically");
    expect(within(row).queryByRole("button", { name: /^Edit / })).toBeNull();
    expect(within(row).queryByRole("button", { name: /^Delete / })).toBeNull();
    expect(within(screen.getByTestId("watch-profiles-yours")).getByRole("button", { name: "Edit My nightcore" })).toBeInTheDocument();
    expect(screen.getByTestId("watch-profiles-shared")).toHaveTextContent("Household");

    // where each setting comes from, and what lowered it
    const effective = await screen.findByTestId("watch-effective-acquisition_mode");
    expect(effective).toHaveTextContent("Add to wishlist");
    expect(effective).toHaveTextContent("Your library defaults");
    expect(effective).toHaveTextContent("can’t request downloads");
    expect(screen.getByTestId("watch-effective")).toHaveTextContent("(nothing set)");

    await user.click(within(row).getByRole("button", { name: "Copy Release Day Collector to edit" }));
    expect(api.copy).toHaveBeenCalledWith("o1");
    const dialog = await screen.findByTestId("watch-profile-dialog");
    const name = within(dialog).getByTestId("profile-name");
    expect(name).toHaveValue("Release Day Collector (copy)");
    fireEvent.change(name, { target: { value: "My release days" } });
    const offsets = within(dialog).getByTestId("profile-reminder-offsets");
    expect(offsets).toHaveValue("1, 0");
    fireEvent.change(offsets, { target: { value: "7, x" } });
    expect(within(dialog).getByTestId("profile-watch")).toHaveTextContent("whole numbers of days");
    await user.click(within(dialog).getByTestId("profile-save"));
    expect(api.update).not.toHaveBeenCalled();
    fireEvent.change(offsets, { target: { value: "7, 0" } });
    await user.click(within(dialog).getByTestId("profile-save"));
    await waitFor(() => expect(api.update).toHaveBeenCalledTimes(1));
    const [id, body] = api.update.mock.calls[0] as [string, { name: string; settings: Record<string, unknown> }];
    expect(id).toBe("c1");
    expect(body.name).toBe("My release days");
    expect(body.settings).toMatchObject({ reminder_offsets: [7, 0], actions: { album: "auto", older_release: "notify" } });
  }, 20_000);

  it("makes a profile your default", async () => {
    api.list.mockResolvedValue({ items: [releaseDay] });
    api.setPrefs.mockResolvedValue({ default_profile_id: "o1" });
    const user = userEvent.setup();
    wrap(<WatchProfilesPage />);
    await user.click(await screen.findByRole("button", { name: "Make Release Day Collector your default monitoring profile" }));
    await waitFor(() => expect(api.setPrefs).toHaveBeenCalledWith({ default_profile_id: "o1" }));
  });

  it("explains itself without collections.use and asks for nothing", async () => {
    permissions = ["library.view", "library.stream"];
    wrap(<WatchProfilesPage />);
    expect(screen.getByText("Monitoring isn’t available for your account")).toBeInTheDocument();
    expect(api.list).not.toHaveBeenCalled();
    expect(api.prefs).not.toHaveBeenCalled();
  });
});

describe("Watch settings: profiles and your data", () => {
  it("chooses the default profile from usable ones and deletes Watch data only after confirming", async () => {
    api.list.mockResolvedValue({ items: [releaseDay, profile({ id: "r1", name: "Imported", needs_review: true })] });
    api.removeData.mockResolvedValue({ deleted: { history: 2, follows: 1 } });
    const user = userEvent.setup();
    const Part = Automation.Component;
    expect(Automation.available).toBe(true);
    wrap(<Part canManageServer={false} />);
    await waitFor(() => expect(screen.getByTestId("watch-default-profile")).not.toBeDisabled());
    await user.click(screen.getByTestId("watch-default-profile"));
    expect(await screen.findByRole("option", { name: "Release Day Collector (official)" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Imported" })).toBeNull();
    await user.keyboard("{Escape}");

    expect(screen.getByTestId("watch-data-export")).toHaveAttribute("href", "/api/v1/me/export");
    await user.click(screen.getByTestId("watch-data-delete-all"));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("never their music");
    expect(api.removeData).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Delete all Watch data" }));
    await waitFor(() => expect(api.removeData).toHaveBeenCalledWith("all"));
  });

  it("leaves out the default profile without collections.use", async () => {
    permissions = ["library.view", "library.stream"];
    const Part = Automation.Component;
    wrap(<Part canManageServer={false} />);
    expect(screen.queryByTestId("watch-default-profile")).toBeNull();
    expect(screen.getByTestId("watch-data")).toBeInTheDocument();
  });
});

describe("Rewind's Watch insights", () => {
  it("shows discovery, acquisition and playback apart, and nothing without verified data", () => {
    const report = {
      watch_insights: {
        discovery: [{ type: "watch_artists_followed", count: 3 }],
        acquisition: [],
        playback: [{ type: "watch_new_favorites", count: 2, tracks: [{ title: "Neon Rain" }] }],
      },
    } as unknown as RewindReport;
    const { unmount } = render(<RewindWatchInsights report={report} />);
    expect(screen.getByTestId("rewind-watch-discovery")).toHaveTextContent("3 artists");
    expect(screen.queryByTestId("rewind-watch-acquisition")).toBeNull();
    expect(screen.getByTestId("rewind-watch-playback")).toHaveTextContent("Neon Rain");
    unmount();
    const { container } = render(<RewindWatchInsights report={{} as RewindReport} />);
    expect(container).toBeEmptyDOMElement();
  });
});
