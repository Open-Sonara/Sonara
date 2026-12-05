import type {
  RemovalPolicy,
  SubscriptionAcquisitionMode,
  SubscriptionEntryStatus,
  SubscriptionMode,
  SubscriptionSchedule,
  SyncRun,
} from "@/lib/api/types";
import { isSpotifyPlaylistLink } from "@/lib/integrations/spotify";

export const SCHEDULE_OPTIONS: { value: SubscriptionSchedule; label: string }[] = [
  { value: "hourly", label: "Every hour" },
  { value: "every_6_hours", label: "Every 6 hours" },
  { value: "every_12_hours", label: "Every 12 hours" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "manual", label: "Only when I click Sync now" },
  { value: "custom", label: "Custom (cron)" },
];

export function scheduleLabel(schedule: SubscriptionSchedule, cron?: string | null): string {
  if (schedule === "custom") return cron ? describeCron(cron) : "Custom schedule";
  if (schedule === "manual") return "Manual only";
  return SCHEDULE_OPTIONS.find((o) => o.value === schedule)?.label ?? schedule;
}

// ---------------------------------------------------------------------------
// Cron (5 fields: minute hour day-of-month month day-of-week)

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MACROS: Record<string, string> = {
  "@hourly": "Every hour",
  "@daily": "Every day at 00:00",
  "@midnight": "Every day at 00:00",
  "@weekly": "Every Sunday at 00:00",
  "@monthly": "Monthly on day 1 at 00:00",
  "@yearly": "Every year on 1 January at 00:00",
  "@annually": "Every year on 1 January at 00:00",
};

interface FieldSpec {
  name: string;
  min: number;
  max: number;
  names?: string[];
  nameOffset?: number;
}

const FIELDS: FieldSpec[] = [
  { name: "minute", min: 0, max: 59 },
  { name: "hour", min: 0, max: 23 },
  { name: "day of month", min: 1, max: 31 },
  { name: "month", min: 1, max: 12, names: MONTHS, nameOffset: 1 },
  { name: "day of week", min: 0, max: 7, names: DAYS, nameOffset: 0 },
];

function parseValue(raw: string, spec: FieldSpec): number | null {
  if (/^\d+$/.test(raw)) return Number(raw);
  const idx = spec.names?.indexOf(raw.toLowerCase()) ?? -1;
  return idx >= 0 ? idx + (spec.nameOffset ?? 0) : null;
}

function validateField(field: string, spec: FieldSpec): string | null {
  for (const item of field.split(",")) {
    if (!item) return `The ${spec.name} field has an empty list item.`;
    const [range, step, extra] = item.split("/");
    if (extra !== undefined) return `The ${spec.name} field has more than one “/”.`;
    if (step !== undefined && !(/^\d+$/.test(step) && Number(step) >= 1)) return `The step in the ${spec.name} field must be a positive number.`;
    if (range === "*") continue;
    const [a, b, more] = range.split("-");
    if (more !== undefined) return `The ${spec.name} field has an invalid range.`;
    const start = parseValue(a, spec);
    if (start === null || start < spec.min || start > spec.max) return `The ${spec.name} must be ${spec.min}–${spec.max}.`;
    if (b !== undefined) {
      const end = parseValue(b, spec);
      if (end === null || end < spec.min || end > spec.max) return `The ${spec.name} must be ${spec.min}–${spec.max}.`;
      if (end < start) return `The ${spec.name} range runs backwards.`;
    }
  }
  return null;
}

/** Client-side feedback; the server re-validates. */
export function validateCron(expression: string): string | null {
  const expr = expression.trim();
  if (!expr) return "Enter a cron expression, e.g. 0 */6 * * *.";
  if (expr.startsWith("@")) return MACROS[expr.toLowerCase()] ? null : "Unknown shortcut. Use @hourly, @daily, @weekly or @monthly.";
  const parts = expr.split(/\s+/);
  if (parts.length !== 5) return "Use five fields: minute hour day-of-month month day-of-week.";
  for (let i = 0; i < 5; i += 1) {
    const error = validateField(parts[i], FIELDS[i]);
    if (error) return error;
  }
  return null;
}

const pad = (n: number) => String(n).padStart(2, "0");

function dayList(field: string): string | null {
  if (field === "1-5" || field.toLowerCase() === "mon-fri") return "weekdays";
  if (field === "0,6" || field === "6,0" || field.toLowerCase() === "sat,sun" || field.toLowerCase() === "sun,sat") return "weekends";
  const items = field.split(",");
  const names: string[] = [];
  for (const item of items) {
    const value = parseValue(item, FIELDS[4]);
    if (value === null) return null;
    names.push(DAY_NAMES[value % 7]);
  }
  if (names.length === 1) return `every ${names[0]}`;
  return `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** Plain-language description for common cron patterns. */
export function describeCron(expression: string): string {
  const expr = expression.trim();
  if (validateCron(expr)) return `Custom schedule (${expr})`;
  if (expr.startsWith("@")) return MACROS[expr.toLowerCase()];
  const [m, h, dom, mon, dow] = expr.split(/\s+/);
  const everyDay = dom === "*" && mon === "*" && dow === "*";
  const fixedMinute = /^\d+$/.test(m);
  const fixedHour = /^\d+$/.test(h);

  if (everyDay && h === "*" && (m === "*" || /^\*\/\d+$/.test(m))) {
    const n = m === "*" ? 1 : Number(m.slice(2));
    return n === 1 ? "Every minute" : `Every ${n} minutes`;
  }
  if (everyDay && fixedMinute && h === "*") return `Every hour at :${pad(Number(m))}`;
  if (everyDay && fixedMinute && /^\*\/\d+$/.test(h)) {
    const n = Number(h.slice(2));
    return n === 1 ? `Every hour at :${pad(Number(m))}` : `Every ${n} hours at :${pad(Number(m))}`;
  }
  if (fixedMinute && fixedHour) {
    const time = `${pad(Number(h))}:${pad(Number(m))}`;
    if (everyDay) return `Every day at ${time}`;
    if (dom === "*" && mon === "*") {
      const days = dayList(dow);
      if (days) return `${days.charAt(0).toUpperCase()}${days.slice(1)} at ${time}`;
    }
    if (/^\d+$/.test(dom) && mon === "*" && dow === "*") return `Monthly on day ${Number(dom)} at ${time}`;
  }
  return `Custom schedule (${expr})`;
}

// ---------------------------------------------------------------------------
// Modes and statuses

export const MODE_INFO: Record<SubscriptionMode, { label: string; description: string }> = {
  sync: {
    label: "Keep in sync",
    description: "Check the source on a schedule and mirror additions, removals and the order into the playlist.",
  },
  snapshot: {
    label: "One-time snapshot",
    description: "Copy the source once. Afterwards it only updates when you click Sync now.",
  },
  metadata_only: {
    label: "Metadata only",
    description: "Track the source and match it against your library, but never download anything.",
  },
};

export const ACQUISITION_INFO: Record<SubscriptionAcquisitionMode, { label: string; description: string }> = {
  none: {
    label: "Don’t download",
    description: "Tracks you don’t have stay as unavailable slots in the playlist.",
  },
  manual_approval: {
    label: "Ask me first",
    description: "Missing tracks wait in Downloads until someone with approval rights accepts them.",
  },
  automatic: {
    label: "Download automatically",
    description: "Missing tracks are downloaded as soon as they’re found.",
  },
  wishlist: {
    label: "Add to my wishlist",
    description: "Tracks you don’t have go to your wishlist; nothing is downloaded.",
  },
};

export const REMOVAL_INFO: Record<RemovalPolicy, { label: string; description: string }> = {
  unlink: { label: "Remove from the playlist", description: "When a track disappears from the source, it leaves the playlist too. The audio file stays in your library." },
  keep: { label: "Keep in the playlist", description: "Tracks stay in the playlist even after the source removes them." },
};

export const SUB_ENTRY_STATUS: Record<SubscriptionEntryStatus, { label: string; tone: "good" | "warn" | "bad" | "neutral" | "active" }> = {
  pending: { label: "Waiting for sync", tone: "neutral" },
  matched: { label: "In your library", tone: "good" },
  unmatched: { label: "Not in your library", tone: "neutral" },
  acquiring: { label: "Downloading", tone: "active" },
  awaiting_approval: { label: "Waiting for approval", tone: "warn" },
  unavailable: { label: "Unavailable at the source", tone: "bad" },
  filtered: { label: "Filtered out", tone: "neutral" },
  failed: { label: "Download failed", tone: "bad" },
  removed: { label: "Removed from the source", tone: "neutral" },
  wishlisted: { label: "On your wishlist", tone: "neutral" },
};

/** Short counts summary for list rows: "12 in library · 3 downloading · 1 unavailable". */
export function countsSummary(counts: Partial<Record<SubscriptionEntryStatus, number>>): string | null {
  const order: [SubscriptionEntryStatus, string][] = [
    ["matched", "in library"],
    ["acquiring", "downloading"],
    ["awaiting_approval", "awaiting approval"],
    ["unmatched", "missing"],
    ["wishlisted", "on your wishlist"],
    ["unavailable", "unavailable"],
    ["failed", "failed"],
    ["filtered", "filtered"],
    ["pending", "pending"],
  ];
  const parts = order.filter(([key]) => (counts[key] ?? 0) > 0).map(([key, label]) => `${(counts[key] ?? 0).toLocaleString()} ${label}`);
  return parts.length ? parts.join(" · ") : null;
}

export function isSyncActive(run: Pick<SyncRun, "state">): boolean {
  return run.state === "queued" || run.state === "running";
}

/** Poll history every 2 s while a sync is queued or running. */
export function syncPollInterval(runs: Pick<SyncRun, "state">[] | undefined): number | false {
  return runs?.some(isSyncActive) ? 2000 : false;
}

export const SYNC_STATE_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "Syncing",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function syncRunSummary(run: SyncRun): string {
  if (isSyncActive(run)) return run.state === "queued" ? "Waiting to start" : "Checking the source…";
  const parts = (
    [
      ["added", run.added],
      ["removed", run.removed],
      ["reordered", run.reordered],
      ["matched", run.matched],
      ["queued for download", run.queued],
      ["unavailable", run.unavailable],
      [run.videos_linked === 1 ? "video linked" : "videos linked", run.videos_linked ?? 0],
      ["changed at the source", run.metadata_changed ?? 0],
      ["replaced", run.replaced ?? 0],
      ["available again", run.newly_available ?? 0],
    ] as const
  )
    .filter(([, n]) => n > 0)
    .map(([label, n]) => `${n.toLocaleString()} ${label}`);
  if (parts.length) return parts.join(" · ");
  return run.state === "completed" ? "No changes" : "—";
}

export const TRIGGER_LABELS: Record<string, string> = {
  created: "first sync",
  manual: "Sync now",
  scheduled: "scheduled",
};

export interface SubscriptionFormValues {
  url?: string;
  schedule: SubscriptionSchedule;
  cron: string;
  min_duration_s: number | null;
  max_duration_s: number | null;
  max_entries: number | null;
}

/** An http(s) address with a host: YouTube, or a feed the server will try to read. */
export function isWebAddress(value: string): boolean {
  try {
    const url = new URL(value.trim());
    return (url.protocol === "https:" || url.protocol === "http:") && url.hostname.length > 0;
  } catch {
    return false;
  }
}

export function validateSubscriptionForm(values: SubscriptionFormValues, { requireUrl }: { requireUrl: boolean }): Record<string, string> {
  const errors: Record<string, string> = {};
  if (requireUrl) {
    const url = (values.url ?? "").trim();
    // Any other web address may be an RSS, Atom or podcast feed; the server reads it to find out.
    if (!isWebAddress(url) && !isSpotifyPlaylistLink(url)) errors.url = "Paste a YouTube playlist or channel link, a Spotify playlist link, or a feed address.";
    else if (!isSpotifyPlaylistLink(url) && /^https?:\/\/(open|play)\.spotify\.com\//i.test(url)) errors.url = "Only Spotify playlists can be followed, not albums, artists or tracks.";
  }
  if (values.schedule === "custom") {
    const cron = validateCron(values.cron);
    if (cron) errors.cron = cron;
  }
  const { min_duration_s: min, max_duration_s: max, max_entries: entries } = values;
  if (min !== null && (!Number.isInteger(min) || min < 0)) errors.min_duration_s = "Use a whole number of seconds, or leave it empty.";
  if (max !== null && (!Number.isInteger(max) || max < 1)) errors.max_duration_s = "Use a whole number of seconds, or leave it empty.";
  if (min !== null && max !== null && !errors.min_duration_s && !errors.max_duration_s && max < min) {
    errors.max_duration_s = "The longest duration must be at least the shortest.";
  }
  if (entries !== null && (!Number.isInteger(entries) || entries < 1 || entries > 10_000)) errors.max_entries = "Use 1–10,000, or leave it empty.";
  return errors;
}
