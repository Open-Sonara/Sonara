import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Schedule } from "@/components/watch/artist/schedule";
import { Reminder } from "@/components/watch/release/reminder";
import { Notifications } from "@/components/watch/settings/notifications";
import { ApiError } from "@/lib/api/errors";
import { BUILT } from "@/lib/watch/built/notify";
import type { CalendarFeedView, CalendarView, ReminderView } from "@/lib/watch/notify";
import type { ReleaseSummary, WatchPreferences } from "@/lib/watch/types";
import { ReleaseCalendarPage } from "./calendar";
import { CalendarFeeds } from "./calendar-feeds";
import { ReleaseBadges } from "./common";
import { NotificationSettings } from "./notification-settings";
import { YourReminders } from "./reminders-list";
import { UpcomingReleasesPage } from "./upcoming";

const { api, prefsGet, prefsUpdate, pickerRelease, forAlbum } = vi.hoisted(() => ({
  api: {
    upcoming: vi.fn(),
    calendar: vi.fn(),
    reminders: vi.fn(),
    remind: vi.fn(),
    cancelReminder: vi.fn(),
    feeds: vi.fn(),
    createFeed: vi.fn(),
    revokeFeed: vi.fn(),
    digest: vi.fn(),
    setDigest: vi.fn(),
    serverSettings: vi.fn(),
    saveServerSettings: vi.fn(),
  },
  prefsGet: vi.fn(),
  prefsUpdate: vi.fn(),
  pickerRelease: vi.fn(),
  forAlbum: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/watch/calendar" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/watch/notify", async (original) => {
  const actual = await original<typeof import("@/lib/watch/notify")>();
  const wrapped = Object.fromEntries(Object.keys(api).map((k) => [k, (...args: unknown[]) => (api as Record<string, (...a: unknown[]) => unknown>)[k](...args)]));
  return { ...actual, notifyApi: { ...actual.notifyApi, ...wrapped } };
});
vi.mock("@/lib/watch/release", async (original) => {
  const actual = await original<typeof import("@/lib/watch/release")>();
  return { ...actual, watchReleaseApi: { ...actual.watchReleaseApi, forAlbum: (id: string) => forAlbum(id) } };
});
vi.mock("@/lib/watch/api", async (original) => {
  const actual = await original<typeof import("@/lib/watch/api")>();
  return {
    ...actual,
    watchPreferencesApi: { get: () => prefsGet(), update: (c: unknown) => prefsUpdate(c) },
    watchPickerApi: { ...actual.watchPickerApi, release: (id: string) => pickerRelease(id) },
  };
});

const RG = "0193a2b4-0000-7000-8000-0000000000e2";
const RG2 = "0193a2b4-0000-7000-8000-0000000000e3";
const ALBUM = "0193a2b4-0000-7000-8000-0000000000a9";

function release(over: Partial<ReleaseSummary> = {}): ReleaseSummary {
  return {
    release_group_id: RG,
    title: "Night Drive",
    artist_name: "Nova Lines",
    artist_id: null,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2031-03-12",
    date_precision: "day",
    date_confidence: "official",
    release_timezone: null,
    lifecycle: "scheduled",
    lifecycle_changed_at: null,
    announced_at: null,
    released_at: null,
    checked_at: null,
    genres: [],
    album_id: null,
    artwork_url: null,
    followed: true,
    monitored: false,
    owned: false,
    ...over,
  };
}

function reminder(over: Partial<ReminderView> = {}): ReminderView {
  return { id: "r1", release_group_id: RG, offset_days: 7, due_on: "2031-03-05", state: "pending", origin: "user", sent_at: null, release: release(), precision: "day", date_seen: "2031-03-12", ...over };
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
    radar: { enabled: true, size: null, age_days: null, refresh_hours: null, max_per_artist: 3, explicit: true, owned_only: false, include_suggestions: false, exclude_played: false, snapshots: false } as WatchPreferences["radar"],
    generated_playlists: {},
    calendar: { view: "month", week_starts: "monday", show_provisional: true, include_videos: false, followed_only: false },
    relevance_weights: {},
    events: {},
    ...over,
  };
}

function feed(over: Partial<CalendarFeedView> = {}): CalendarFeedView {
  return { id: "f1", name: "My releases", prefix: "cal_abcdef", filters: { followed_only: false, monitored_only: false, primary_types: [], genres: [], labels: [] }, created_at: "2031-03-01T10:00:00Z", last_used_at: null, revoked_at: null, ...over };
}

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.reminders.mockResolvedValue({ items: [] });
  api.remind.mockResolvedValue({ items: [reminder()] });
  api.cancelReminder.mockResolvedValue(undefined);
  api.digest.mockResolvedValue({ frequency: "daily", chosen: null, server_default: "daily", available: true, muted: false });
  api.feeds.mockResolvedValue({ items: [] });
  prefsGet.mockResolvedValue(prefs());
  prefsUpdate.mockImplementation((c: Partial<WatchPreferences>) => Promise.resolve(prefs(c)));
});

describe("Watch center pages (WN)", () => {
  it("are listed once built", () => {
    expect(BUILT).toEqual(["upcoming", "calendar", "notifications"]);
  });
});

describe("Upcoming releases", () => {
  it("lists releases by period with their real precision and a reminder control", async () => {
    api.upcoming.mockResolvedValue({ items: [release(), release({ release_group_id: RG2, title: "Glass Rooms", date: "2031-03", date_precision: "month", date_confidence: "unconfirmed" })] });
    wrap(<UpcomingReleasesPage />);
    const rows = await screen.findAllByTestId("upcoming-release");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTestId("upcoming-date")).toHaveTextContent("Expected 12 March 2031");
    expect(within(rows[1]).getByTestId("upcoming-date")).toHaveTextContent("Expected in March 2031");
    expect(rows[1]).toHaveTextContent("Date not confirmed");
    expect(screen.getByRole("heading", { name: "March 2031" })).toBeInTheDocument();
    expect(api.upcoming).toHaveBeenCalledWith({ days: 90, limit: 500, followed: undefined, monitored: undefined, confirmed: undefined });
    await userEvent.click(within(rows[0]).getByRole("button", { name: "Remind me of Night Drive" }));
    await waitFor(() => expect(api.remind).toHaveBeenCalledWith(RG, null));
  });

  it("calls a release acquired automatically only when it is, and suggestions not acquisition at all", () => {
    const badges = (mode: string | null) => render(<ReleaseBadges release={release({ acquisition_mode: mode })} />).container.textContent;
    expect(badges("auto")).toBe("Acquired automatically");
    expect(badges("ask")).toBe("Acquisition on");
    expect(badges("wishlist")).toBe("Acquisition on");
    expect(badges("suggest")).toBe("");
    expect(badges("disabled")).toBe("");
    expect(badges(null)).toBe("");
  });

  it("says plainly when nothing is on the way", async () => {
    api.upcoming.mockResolvedValue({ items: [] });
    wrap(<UpcomingReleasesPage />);
    expect(await screen.findByText("No releases on the way")).toBeInTheDocument();
  });

  it("offers to stop reminders that are set", async () => {
    api.upcoming.mockResolvedValue({ items: [release()] });
    api.reminders.mockResolvedValue({ items: [reminder(), reminder({ id: "r2", offset_days: 1 })] });
    wrap(<UpcomingReleasesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Stop reminders for Night Drive" }));
    await waitFor(() => expect(api.cancelReminder).toHaveBeenCalledTimes(2));
  });
});

function view(over: Partial<CalendarView> = {}): CalendarView {
  return {
    start: "2031-02-24",
    end: "2031-04-06",
    timezone: "UTC",
    days: [{ day: "2031-03-12", releases: [release()], videos: [], albums: [] }],
    bands: [{ precision: "month", label: "2031-03", releases: [release({ release_group_id: RG2, title: "Glass Rooms", date: "2031-03", date_precision: "month" })], albums: [] }],
    local_only: false,
    videos_unavailable: false,
    ...over,
  };
}

describe("Release calendar", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2031-03-10T12:00:00Z") });
    return () => vi.useRealTimers();
  });

  it("opens as the person chose and names a music video's channel", async () => {
    prefsGet.mockResolvedValue(prefs({ calendar: { view: "agenda", week_starts: "sunday", show_provisional: true, include_videos: true, followed_only: false } }));
    const video = { id: "v1", title: "Neon Sign", channel: "Nova Lines VEVO", discovered_at: "2031-03-12T09:00:00Z" };
    api.calendar.mockResolvedValue(view({ days: [{ day: "2031-03-12", releases: [], videos: [video], albums: [] }], bands: [] }));
    wrap(<ReleaseCalendarPage />);
    expect(await screen.findByTestId("calendar-video")).toHaveTextContent("Music video found: Neon Sign · Nova Lines VEVO");
    expect(screen.getByRole("button", { name: "Agenda" })).toHaveAttribute("aria-pressed", "true");
    expect(api.calendar).toHaveBeenCalledWith("2031-03-01", "2031-03-31", expect.objectContaining({ videos: true }));
  });

  it("shows the month with bands for dates known only to the month", async () => {
    api.calendar.mockResolvedValue(view());
    wrap(<ReleaseCalendarPage />);
    const grid = await screen.findByRole("grid", { name: "March 2031" });
    expect(api.calendar).toHaveBeenCalledWith("2031-02-24", "2031-04-06", expect.any(Object));
    expect(within(grid).getByRole("gridcell", { name: /Wednesday 12 March 2031: 1 expected, Night Drive/ })).toBeInTheDocument();
    expect(within(grid).getByRole("gridcell", { name: /Monday 10 March 2031, today: nothing expected/ })).toHaveAttribute("tabindex", "0");
    const band = screen.getByTestId("calendar-band");
    expect(band).toHaveTextContent("Sometime in March 2031");
    expect(band).toHaveTextContent("Glass Rooms");
    // Never on a day: the month-only release isn't in any cell.
    expect(within(grid).queryByText(/Glass Rooms/)).not.toBeInTheDocument();
  });

  it("is usable from the keyboard", async () => {
    api.calendar.mockResolvedValue(view());
    wrap(<ReleaseCalendarPage />);
    const grid = await screen.findByRole("grid", { name: "March 2031" });
    const today = within(grid).getByRole("gridcell", { name: /Monday 10 March 2031/ });
    today.focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    const target = within(grid).getByRole("gridcell", { name: /Wednesday 12 March 2031/ });
    expect(target).toHaveFocus();
    expect(target).toHaveAttribute("tabindex", "0");
    await userEvent.keyboard("{Enter}");
    expect(target).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("calendar-selected-day")).toHaveTextContent("Night Drive");
    await userEvent.keyboard("{PageDown}");
    expect(await screen.findByRole("grid", { name: "April 2031" })).toBeInTheDocument();
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith("2031-03-31", "2031-05-04", expect.any(Object)));
    expect(screen.getByRole("gridcell", { name: /Saturday 12 April 2031/ })).toHaveFocus();
  });

  it("switches views and says when only the library is shown", async () => {
    api.calendar.mockResolvedValue(view({ local_only: true, bands: [], days: [{ day: "2031-03-12", releases: [], videos: [], albums: [{ album_id: ALBUM, title: "Old Tapes", artist_id: null, artist_name: "Nova Lines", date: "2031-03-12", precision: "day" }] }] }));
    wrap(<ReleaseCalendarPage />);
    expect(await screen.findByTestId("calendar-local-only")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Agenda" }));
    expect(screen.getByRole("button", { name: "Agenda" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith("2031-03-01", "2031-03-31", expect.any(Object)));
    await userEvent.click(screen.getByRole("button", { name: "Timeline" }));
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith("2031-03-10", "2032-03-09", expect.any(Object)));
    expect(screen.getByTestId("calendar-title")).toHaveTextContent("The next 12 months");
    await userEvent.click(screen.getByRole("button", { name: "Recently released" }));
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith("2031-02-08", "2031-03-10", expect.any(Object)));
  });
});

describe("Notification settings", () => {
  it("saves the kinds, reminder days and quiet hours", async () => {
    wrap(<NotificationSettings />);
    const delayed = await screen.findByRole("checkbox", { name: "Release delayed" });
    expect(delayed).toBeChecked();
    await userEvent.click(delayed);
    await waitFor(() => expect(prefsUpdate).toHaveBeenCalledWith({ events: { release_delayed: false } }));

    const days = screen.getByRole("textbox", { name: "When" });
    await userEvent.type(days, "1,2,3,4,5,6");
    expect(screen.getByText(/Up to five whole numbers/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save reminder days" })).toBeDisabled();
    await userEvent.clear(days);
    await userEvent.type(days, "0 7");
    expect(screen.getByText("7 days before, On the day")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save reminder days" }));
    await waitFor(() => expect(prefsUpdate).toHaveBeenLastCalledWith({ reminder_offsets: [7, 0] }));

    await userEvent.click(screen.getByRole("switch", { name: "Quiet hours" }));
    await waitFor(() => expect(prefsUpdate).toHaveBeenLastCalledWith({ quiet_hours: { enabled: true, start: "22:00", end: "07:00" } }));
    expect(screen.getByText(/through a notification module/)).toBeInTheDocument();
  });

  it("saves how the release calendar opens (the whole calendar object)", async () => {
    wrap(<NotificationSettings />);
    const defaults = await screen.findByTestId("watch-calendar-defaults");
    await userEvent.click(within(defaults).getByRole("switch", { name: "Only artists I follow" }));
    await waitFor(() =>
      expect(prefsUpdate).toHaveBeenLastCalledWith({ calendar: { view: "month", week_starts: "monday", show_provisional: true, include_videos: false, followed_only: true } }),
    );
    await userEvent.click(within(defaults).getByRole("switch", { name: "Show music videos on the day they were found" }));
    await waitFor(() => expect(prefsUpdate).toHaveBeenLastCalledWith({ calendar: expect.objectContaining({ include_videos: true }) }));
  });

  it("says when the server sends everything at once", async () => {
    api.digest.mockResolvedValue({ frequency: "instant", chosen: null, server_default: "instant", available: false, muted: true });
    wrap(<NotificationSettings />);
    expect(await screen.findByText(/summaries are turned off/)).toBeInTheDocument();
    expect(screen.getByText(/You turned Watch notifications off/)).toBeInTheDocument();
  });

  it("shows the server's defaults only to people who manage the server", async () => {
    api.serverSettings.mockResolvedValue({ calendar_feeds_enabled: true, max_calendar_feeds_per_user: 5, reminder_offsets_days: [7, 1, 0], digest_frequency: "daily", other: 1 });
    api.saveServerSettings.mockImplementation((changes: object) => Promise.resolve({ calendar_feeds_enabled: true, max_calendar_feeds_per_user: 5, reminder_offsets_days: [7, 1, 0], digest_frequency: "daily", other: 1, ...changes }));
    const { Component } = Notifications;
    expect(Notifications.available).toBe(true);
    const { unmount } = wrap(<Component canManageServer={false} />);
    await screen.findByTestId("watch-notification-settings");
    expect(screen.queryByTestId("watch-server-notify")).not.toBeInTheDocument();
    unmount();
    wrap(<Component canManageServer />);
    const cap = await screen.findByRole("textbox", { name: "Calendar feeds per person" });
    await userEvent.clear(cap);
    await userEvent.type(cap, "101");
    expect(screen.getByText("A whole number, 0–100")).toBeInTheDocument();
    await userEvent.clear(cap);
    await userEvent.type(cap, "2");
    await userEvent.click(within(screen.getByTestId("watch-server-notify")).getByRole("button", { name: "Save" }));
    // Only the changed key: the save merges it into the group as it is on the server then, not into this copy.
    await waitFor(() => expect(api.saveServerSettings).toHaveBeenCalledWith({ max_calendar_feeds_per_user: 2 }));
  });
});

describe("Calendar feeds", () => {
  it("shows a new feed's address once, then only its prefix", async () => {
    api.createFeed.mockResolvedValue({ ...feed(), token: "cal_abcdefSECRET", url: "/api/v1/public/calendar/cal_abcdefSECRET.ics" });
    wrap(<CalendarFeeds />);
    expect(await screen.findByText("No calendar feeds yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "Only artists I follow" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Albums" }));
    api.feeds.mockResolvedValue({ items: [feed({ filters: { followed_only: true, monitored_only: false, primary_types: ["album"], genres: [], labels: [] } })] });
    await userEvent.click(screen.getByRole("button", { name: "Make a calendar feed" }));
    await waitFor(() => expect(api.createFeed).toHaveBeenCalledWith("My releases", { followed_only: true, monitored_only: false, primary_types: ["album"] }));
    const dialog = await screen.findByTestId("calendar-feed-created");
    expect(within(dialog).getByTestId("calendar-feed-url")).toHaveTextContent(`${window.location.origin}/api/v1/public/calendar/cal_abcdefSECRET.ics`);
    expect(within(dialog).getByText(/won’t be shown again/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "I’ve copied it" }));
    await waitFor(() => expect(screen.queryByTestId("calendar-feed-created")).not.toBeInTheDocument());
    const row = await screen.findByTestId("calendar-feed");
    expect(row).toHaveTextContent("cal_abcdef…");
    expect(row).toHaveTextContent("Only followed artists · Album");
    expect(screen.queryByText(/SECRET/)).not.toBeInTheDocument();
  });

  it("revokes after confirming, and removes a revoked feed", async () => {
    api.feeds.mockResolvedValue({ items: [feed(), feed({ id: "f2", name: "Old", revoked_at: "2031-03-02T10:00:00Z" })] });
    api.revokeFeed.mockResolvedValue(undefined);
    wrap(<CalendarFeeds />);
    await userEvent.click(await screen.findByRole("button", { name: "Revoke My releases" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("stop getting updates at once");
    await userEvent.click(within(confirm).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(api.revokeFeed).toHaveBeenCalledWith("f1"));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Remove Old" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.revokeFeed).toHaveBeenLastCalledWith("f2"));
  });
});

describe("Your reminders", () => {
  it("lists reminders and cancels a waiting one", async () => {
    api.reminders.mockResolvedValue({ items: [reminder(), reminder({ id: "r2", offset_days: 0, due_on: null, state: "sent", release: release({ date: "2031-05", date_precision: "month" }) })] });
    wrap(<YourReminders />);
    const rows = await screen.findAllByTestId("watch-reminder");
    expect(rows[0]).toHaveTextContent("7 days before · 5 March 2031");
    expect(rows[0]).toHaveTextContent("Waiting");
    expect(rows[1]).toHaveTextContent("On the day · when the day is announced");
    expect(within(rows[1]).queryByRole("button")).not.toBeInTheDocument();
    await userEvent.click(within(rows[0]).getByRole("button", { name: /Cancel the reminder for Night Drive/ }));
    await waitFor(() => expect(api.cancelReminder).toHaveBeenCalledWith("r1"));
  });
});

describe("Watch panel parts", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2031-03-10T12:00:00Z") });
    return () => vi.useRealTimers();
  });

  it("lists an artist's upcoming releases, or says there are none", async () => {
    expect(Schedule.available).toBe(true);
    api.upcoming.mockResolvedValue({ items: [] });
    const { Component } = Schedule;
    wrap(<Component artistId="a1" name="Nova Lines" />);
    expect(await screen.findByTestId("artist-schedule-empty")).toHaveTextContent("No upcoming releases from Nova Lines are known in the next year.");
    expect(api.upcoming).toHaveBeenCalledWith({ artist_id: "a1", days: 365, limit: 20 });
  });

  it("sets reminders on a release with chosen days", async () => {
    expect(Reminder.available).toBe(true);
    pickerRelease.mockResolvedValue({ summary: release() });
    const { Component } = Reminder;
    wrap(<Component releaseGroupId={RG} title="Night Drive" surface="release" />);
    const days = await screen.findByRole("textbox", { name: /Days before/ });
    await userEvent.type(days, "3, 0");
    await userEvent.click(screen.getByRole("button", { name: "Remind me" }));
    await waitFor(() => expect(api.remind).toHaveBeenCalledWith(RG, [3, 0]));
    expect(api.reminders).toHaveBeenCalledWith({ release_group_id: RG });
  });

  it("is honest about releases it can't remind of", async () => {
    const { Component } = Reminder;
    forAlbum.mockResolvedValue({ items: [release({ date: "2030-01-01", lifecycle: "released" })], next_cursor: null });
    const first = wrap(<Component albumId={ALBUM} title="Night Drive" surface="album" />);
    expect(await screen.findByTestId("release-reminder-past")).toHaveTextContent("already out");
    first.unmount();

    forAlbum.mockResolvedValue({ items: [], next_cursor: null });
    const second = wrap(<Component albumId={ALBUM} title="Night Drive" surface="album" />);
    expect(await screen.findByTestId("release-reminder-unmatched")).toBeInTheDocument();
    second.unmount();

    forAlbum.mockRejectedValue(new ApiError({ status: 501, code: "not_supported", message: "Release lists isn't built yet." }));
    wrap(<Component albumId={ALBUM} title="Night Drive" surface="album" />);
    expect(await screen.findByTestId("release-reminder-unavailable")).toHaveTextContent("Release details aren’t available on this server yet");
  });
});
