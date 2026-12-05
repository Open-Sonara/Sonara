/**
 * Sonara Watch (Phase 37), WN: the client for upcoming releases, the release calendar, reminders, how Watch
 * notifications reach the person (`/watch/digest`) and private calendar feeds, plus the date arithmetic the calendar
 * views share. Query keys sit under `watchKeys` roots so the real-time handler's resync refreshes them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { watchKeys, watchQuery } from "./api";
import { type WatchSettingsGroup, watchServerSettingsApi, watchServerSettingsKey } from "./server-settings";
import type { DatePrecision, ReleaseSummary, WatchNotifyEvent, WatchPage } from "./types";

// --- shapes (server: services/watch/calendar.py, reminders.py, calendar_feeds.py, notify.py) ----------------------

/** The calendar's filters (`GET /watch/calendar`; `GET /watch/upcoming` takes the first ones). */
export interface CalendarFilters {
  followed?: boolean;
  monitored?: boolean;
  genre?: string[];
  label?: string[];
  primary_type?: string[];
  /** true: day dates with an official or catalog date only; false: the rest (provisional). */
  confirmed?: boolean;
  acquired?: boolean;
  missing?: boolean;
  videos?: boolean;
  artist_id?: UUID;
}

/** A music video on the day it was found (WM's `VideoView`; videos have no reliable release dates). */
export interface CalendarVideo {
  id: UUID;
  title: string;
  /** The channel that published it. */
  channel: string | null;
  discovered_at: string;
  [key: string]: unknown;
}

/** An owned album by its tagged date, when there's no catalog data for the person. */
export interface LocalAlbum {
  album_id: UUID;
  title: string;
  artist_id: UUID | null;
  artist_name: string | null;
  date: string;
  precision: "day" | "year";
}

export interface CalendarDay {
  /** YYYY-MM-DD in the person's time zone. */
  day: string;
  releases: ReleaseSummary[];
  videos: CalendarVideo[];
  albums: LocalAlbum[];
}

/** Releases known only to a month or a year ("Sometime in May 2026"). */
export interface CalendarBand {
  precision: "month" | "year";
  /** 2026-05 or 2026. */
  label: string;
  releases: ReleaseSummary[];
  albums: LocalAlbum[];
}

export interface CalendarView {
  start: string;
  end: string;
  timezone: string;
  days: CalendarDay[];
  bands: CalendarBand[];
  local_only: boolean;
  videos_unavailable: boolean;
}

export type ReminderState = "pending" | "sent" | "cancelled" | "skipped";

export interface ReminderView {
  id: UUID;
  release_group_id: UUID;
  offset_days: number;
  /** A day in the person's time zone; null while the release's day isn't known. */
  due_on: string | null;
  state: ReminderState;
  origin: "auto" | "user" | "flow";
  sent_at: string | null;
  release: ReleaseSummary | null;
  precision: DatePrecision;
  date_seen: string | null;
}

export interface FeedFilters {
  followed_only: boolean;
  monitored_only: boolean;
  primary_types: string[];
  genres: string[];
  labels: string[];
}

export interface CalendarFeedView {
  id: UUID;
  name: string;
  prefix: string;
  filters: FeedFilters;
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
}

/** A new feed: `token` and `url` are in this answer only. */
export interface CreatedFeed extends CalendarFeedView {
  token: string;
  url: string;
}

export type DigestFrequency = "instant" | "daily" | "weekly";

export interface DigestSettings {
  frequency: DigestFrequency;
  /** null: the server's default. */
  chosen: DigestFrequency | null;
  server_default: DigestFrequency;
  /** The server offers digests (its `watch.digest_frequency` isn't off). */
  available: boolean;
  /** The person muted Watch notifications. */
  muted: boolean;
}

/** The server's Watch keys this area edits (`/settings/watch`, read-modify-write). */
export interface WatchServerNotifySettings {
  calendar_feeds_enabled: boolean;
  max_calendar_feeds_per_user: number;
  reminder_offsets_days: number[];
  digest_frequency: "off" | "daily" | "weekly";
}

// --- the client ---------------------------------------------------------------------------------------------------

export const notifyApi = {
  upcoming: (params: CalendarFilters & { days?: number; limit?: number } = {}) => api.get<{ items: ReleaseSummary[] }>(`/watch/upcoming${watchQuery(params)}`),
  calendar: (start: string, end: string, filters: CalendarFilters = {}) => api.get<CalendarView>(`/watch/calendar${watchQuery({ start, end, ...filters })}`),
  reminders: (params: { state?: ReminderState; release_group_id?: UUID } = {}) => api.get<{ items: ReminderView[] }>(`/watch/reminders${watchQuery(params)}`),
  /** Remind me of a release: `offsets` in days before (null: my defaults). */
  remind: (releaseGroupId: UUID, offsets: number[] | null = null) => api.post<{ items: ReminderView[] }>("/watch/reminders", { release_group_id: releaseGroupId, offsets }),
  cancelReminder: (id: UUID) => api.delete<void>(`/watch/reminders/${encodeURIComponent(id)}`),
  /** The release group of a local album (WR's release list), for the album page's reminder control. */
  releaseForAlbum: (albumId: UUID) => api.get<WatchPage<ReleaseSummary>>(`/watch/releases${watchQuery({ album_id: albumId, limit: 1 })}`),
  feeds: () => api.get<{ items: CalendarFeedView[] }>("/watch/calendar-feeds"),
  createFeed: (name: string, filters: Partial<FeedFilters> = {}) => api.post<CreatedFeed>("/watch/calendar-feeds", { name, filters }),
  /** Revoke a feed (a revoked one is removed from the list). */
  revokeFeed: (id: UUID) => api.delete<void>(`/watch/calendar-feeds/${encodeURIComponent(id)}`),
  digest: () => api.get<DigestSettings>("/watch/digest"),
  setDigest: (frequency: DigestFrequency | null) => api.put<DigestSettings>("/watch/digest", { frequency }),
  /** The server's Watch settings group, whole. */
  serverSettings: () => watchServerSettingsApi.get() as Promise<WatchServerNotifySettings & WatchSettingsGroup>,
  /** PUT replaces the whole group, so the save reads it again and merges `changes` into what's there now. */
  saveServerSettings: (changes: Partial<WatchServerNotifySettings>) => watchServerSettingsApi.save(changes) as Promise<WatchServerNotifySettings & WatchSettingsGroup>,
};

export const notifyKeys = {
  upcoming: (params: object = {}) => [...watchKeys.upcoming, params] as const,
  calendar: (start: string, end: string, filters: object = {}) => [...watchKeys.calendar, start, end, filters] as const,
  reminders: (params: object = {}) => [...watchKeys.reminders, params] as const,
  releaseForAlbum: (albumId: UUID) => [...watchKeys.releases, "album", albumId] as const,
  feeds: [...watchKeys.calendar, "feeds"] as const,
  digest: ["watch", "digest"] as const,
  /** The `watch` settings group: one key for every section that shows it. */
  server: watchServerSettingsKey,
};

// --- dates --------------------------------------------------------------------------------------------------------

export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"] as const;
export const WEEKDAYS_MONDAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] as const;
export const WEEKDAYS_SUNDAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"] as const;
const WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"] as const;

/** A day as YYYY-MM-DD (calendar days, no time zone involved). */
export function isoDay(year: number, month: number, day: number): string {
  const d = new Date(Date.UTC(year, month - 1, day));
  return d.toISOString().slice(0, 10);
}

/** Today in a time zone (the person's, as the server reported it), as YYYY-MM-DD. */
export function todayIn(timezone: string | null | undefined, now: Date = new Date()): string {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone: timezone || "UTC", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
    if (/^\d{4}-\d{2}-\d{2}$/.test(parts)) return parts;
  } catch {
    // an unknown zone: UTC below
  }
  return now.toISOString().slice(0, 10);
}

export function addDays(day: string, n: number): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** 0 = Sunday … 6 = Saturday. */
export function weekday(day: string): number {
  return new Date(`${day}T00:00:00Z`).getUTCDay();
}

export function weekStart(day: string, weekStarts: "monday" | "sunday"): string {
  const back = weekStarts === "monday" ? (weekday(day) + 6) % 7 : weekday(day);
  return addDays(day, -back);
}

export function monthOf(day: string): { year: number; month: number } {
  return { year: Number(day.slice(0, 4)), month: Number(day.slice(5, 7)) };
}

export function shiftMonth(year: number, month: number, by: number): { year: number; month: number } {
  const index = year * 12 + (month - 1) + by;
  return { year: Math.floor(index / 12), month: (index % 12) + 1 };
}

export function lastDayOfMonth(year: number, month: number): string {
  return isoDay(year, month + 1, 0);
}

/** The month as whole weeks (each 7 days, the first starting on the person's week start). */
export function monthGrid(year: number, month: number, weekStarts: "monday" | "sunday"): string[][] {
  const first = weekStart(isoDay(year, month, 1), weekStarts);
  const last = lastDayOfMonth(year, month);
  const weeks: string[][] = [];
  for (let start = first; start <= last; start = addDays(start, 7)) weeks.push(Array.from({ length: 7 }, (_, i) => addDays(start, i)));
  return weeks;
}

/** "12 March 2027", "March 2027" or "2027": a date at its precision, never a day that wasn't given. */
export function dateLabel(date: string | null | undefined, precision?: DatePrecision | null): string {
  if (!date) return "Date not announced";
  const [y, m, d] = date.split("-");
  const kind = precision && precision !== "unknown" && precision !== "window" ? precision : d ? "day" : m ? "month" : "year";
  const month = m ? MONTHS[Number(m) - 1] : undefined;
  if (kind === "day" && month && d) return `${Number(d)} ${month} ${y}`;
  if ((kind === "day" || kind === "month") && month) return `${month} ${y}`;
  return y ?? date;
}

/** "Sometime in May 2026" / "Sometime in 2026". */
export function bandLabel(label: string): string {
  return `Sometime in ${dateLabel(label)}`;
}

/** "Thursday 12 March" (a day heading in lists). */
export function dayHeading(day: string, withYear = false): string {
  const { year, month } = monthOf(day);
  const text = `${WEEKDAY_NAMES[weekday(day)]} ${Number(day.slice(8, 10))} ${MONTHS[month - 1]}`;
  return withYear ? `${text} ${year}` : text;
}

/** When a release is expected, as a person reads it: "Expected 12 March 2027" / "Expected in March 2027". */
export function expectedText(release: Pick<ReleaseSummary, "date" | "date_precision">): string {
  if (!release.date) return "Date not announced";
  const when = dateLabel(release.date, release.date_precision);
  return release.date_precision === "day" || release.date.length === 10 ? `Expected ${when}` : `Expected in ${when}`;
}

/** A date the catalog isn't sure of: the badge text, else null. */
export function uncertainText(release: Pick<ReleaseSummary, "date_confidence" | "lifecycle">): string | null {
  if (release.date_confidence === "conflicting") return "Sources disagree on the date";
  if (release.date_confidence === "unconfirmed" || release.lifecycle === "unconfirmed") return "Date not confirmed";
  return null;
}

// --- reminders ----------------------------------------------------------------------------------------------------

/** "On the day", "1 day before", "7 days before". */
export function offsetText(days: number): string {
  if (days === 0) return "On the day";
  return `${days} day${days === 1 ? "" : "s"} before`;
}

/** Offsets typed as "7, 1, 0": distinct whole days 0–365, largest first; null when something isn't. */
export function parseOffsets(text: string): number[] | null {
  const parts = text
    .split(/[\s,;]+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0 || parts.length > 5) return null;
  const values = parts.map((p) => (/^\d{1,3}$/.test(p) ? Number(p) : Number.NaN));
  if (values.some((v) => Number.isNaN(v) || v > 365)) return null;
  return [...new Set(values)].sort((a, b) => b - a);
}

export const REMINDER_STATE_LABELS: Record<ReminderState, string> = {
  pending: "Waiting",
  sent: "Sent",
  cancelled: "Cancelled",
  skipped: "Skipped",
};

/** A reminder as a line: "7 days before · 5 March 2027", "On the day · when the day is announced". */
export function reminderText(r: Pick<ReminderView, "offset_days" | "due_on">): string {
  return `${offsetText(r.offset_days)} · ${r.due_on ? dateLabel(r.due_on, "day") : "when the day is announced"}`;
}

/** Whether a release can still be reminded of (not out, cancelled or withdrawn; its date not passed). */
export function stillToCome(release: Pick<ReleaseSummary, "date" | "lifecycle">, today: string): boolean {
  if (["cancelled", "withdrawn", "unavailable", "archived"].includes(release.lifecycle)) return false;
  if (!release.date) return ["unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "delayed"].includes(release.lifecycle);
  if (release.date.length === 10) return release.date >= today;
  if (["released", "available"].includes(release.lifecycle)) return false;
  const end = release.date.length === 7 ? lastDayOfMonth(Number(release.date.slice(0, 4)), Number(release.date.slice(5, 7))) : `${release.date.slice(0, 4)}-12-31`;
  return end >= today;
}

// --- notifications ------------------------------------------------------------------------------------------------

/** What each Watch notification kind means, for the choices (sentence case). */
export const NOTIFY_EVENT_LABELS: Record<WatchNotifyEvent, { label: string; description: string }> = {
  release_announced: { label: "Release announced", description: "A new release of an artist you follow or monitor is listed." },
  release_date_changed: { label: "Date changed", description: "A release’s date moved or became more precise." },
  release_delayed: { label: "Release delayed", description: "A release was pushed back." },
  release_cancelled: { label: "Release cancelled", description: "A release was cancelled or withdrawn." },
  release_day: { label: "Release day", description: "A release you have reminders for is expected today." },
  release_available: { label: "Release out", description: "A release came out." },
  reminder: { label: "Reminders", description: "The days before a release, as you chose." },
  discovery: { label: "Discoveries", description: "Your monitoring targets and searches found something." },
  collaboration: { label: "Collaborations", description: "An artist you follow appears on someone else’s release." },
  music_video: { label: "Music videos", description: "A new music video of what you monitor." },
  playlist_changed: { label: "External playlist changes", description: "A playlist you subscribe to changed." },
  monitoring_problem: { label: "Monitoring problems", description: "A catalog service keeps failing for what you monitor (always sent at once)." },
};

export const DIGEST_LABELS: Record<DigestFrequency, string> = {
  instant: "As they happen",
  daily: "One daily summary",
  weekly: "One weekly summary",
};

/** HH:MM (24-hour). */
export function validClock(value: string): boolean {
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
}

// --- calendar feeds -----------------------------------------------------------------------------------------------

/** The feed's full address: the server answers with a path when it doesn't know its public address. */
export function feedAddress(url: string, origin: string): string {
  try {
    return new URL(url, origin).toString();
  } catch {
    return url;
  }
}

/** The same address for calendar apps that subscribe through `webcal:` links. */
export function webcalAddress(address: string): string {
  return address.replace(/^https?:\/\//, "webcal://");
}

/** "Album · Single" filters of a feed, or "All your releases". */
export function feedFilterText(filters: Partial<FeedFilters>): string {
  const parts: string[] = [];
  if (filters.followed_only) parts.push("followed artists");
  if (filters.monitored_only) parts.push("monitored");
  if (filters.primary_types?.length) parts.push(filters.primary_types.map((t) => (t === "ep" ? "EP" : t.charAt(0).toUpperCase() + t.slice(1))).join(", "));
  if (filters.genres?.length) parts.push(filters.genres.join(", "));
  if (filters.labels?.length) parts.push(`labels: ${filters.labels.join(", ")}`);
  return parts.length ? `Only ${parts.join(" · ")}` : "All your releases";
}
