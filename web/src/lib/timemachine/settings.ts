/**
 * Sonara Time Machine (Phase 41), W1: your Time Machine preferences (`GET`/`PUT /timemachine/preferences`, every field
 * of decisions §14 with the API's ranges), the server's `timemachine` settings group for administrators
 * (`GET`/`PUT /settings/timemachine`, `system.manage`; it lives in the Time Machine center like Watch's and Migration's
 * groups live in theirs), exclusions (`/timemachine/exclusions`) and deleting all Time Machine data
 * (`DELETE /timemachine/data`, a job). Preferences and deleting answer while Time Machine is off; nothing is deleted
 * by turning it off.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { JobAccepted, TimeMachinePreferences } from "./types";

/** The API's ranges (docs/API.md "Time Machine → Preferences"). */
export const PREFERENCE_RANGES = {
  notify_hour: [0, 23],
  on_this_day_window: [0, 7],
  session_gap_min: [5, 240],
  min_plays: [1, 1000],
  min_days_since: [30, 3650],
  max_recent_plays: [0, 20],
  recent_days: [30, 1825],
  min_affinity: [0, 1],
  forgotten_periods: [0, 5],
} as const;

export const SUBSTITUTION_MODES: { value: TimeMachinePreferences["substitution"]["mode"]; label: string; description: string }[] = [
  { value: "exact", label: "Exactly the recording played", description: "The same recording; Sonara picks its current file." },
  { value: "equivalent", label: "The same recording, any file", description: "The same recording from whichever of its files can play." },
  { value: "related_approved", label: "Or a version I approved", description: "Like the above, and a recording that can’t play is replaced by a version you approved for it." },
];

export const UNAVAILABLE_CHOICES: { value: TimeMachinePreferences["substitution"]["unavailable"]; label: string }[] = [
  { value: "reference", label: "Show them in place, not playable" },
  { value: "skip", label: "Leave them out of lists" },
];

export const ERA_WINDOWS: { value: TimeMachinePreferences["era_window"]; label: string }[] = [
  { value: "quarter", label: "Quarters" },
  { value: "half", label: "Half-years" },
  { value: "year", label: "Years" },
];

const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

const inRange = (v: number, [lo, hi]: readonly [number, number]) => Number.isFinite(v) && v >= lo && v <= hi;
const whole = (v: number) => Number.isInteger(v);

/** Per-field messages for a draft, keyed like the API's field errors (`quiet_hours.start`, `forgotten.min_plays`). */
export function validatePreferences(p: TimeMachinePreferences): Record<string, string> {
  const errors: Record<string, string> = {};
  const check = (key: string, value: number, range: readonly [number, number], integer = true) => {
    if (!inRange(value, range) || (integer && !whole(value))) errors[key] = `Enter ${integer ? "a whole number" : "a number"} from ${range[0]} to ${range[1]}.`;
  };
  check("notify_hour", p.notify_hour, PREFERENCE_RANGES.notify_hour);
  check("on_this_day_window", p.on_this_day_window, PREFERENCE_RANGES.on_this_day_window);
  check("session_gap_min", p.session_gap_min, PREFERENCE_RANGES.session_gap_min);
  check("forgotten.min_plays", p.forgotten.min_plays, PREFERENCE_RANGES.min_plays);
  check("forgotten.min_days_since", p.forgotten.min_days_since, PREFERENCE_RANGES.min_days_since);
  check("forgotten.max_recent_plays", p.forgotten.max_recent_plays, PREFERENCE_RANGES.max_recent_plays);
  check("forgotten.recent_days", p.forgotten.recent_days, PREFERENCE_RANGES.recent_days);
  check("forgotten.min_affinity", p.forgotten.min_affinity, PREFERENCE_RANGES.min_affinity, false);
  if (p.forgotten.periods.length > PREFERENCE_RANGES.forgotten_periods[1]) errors["forgotten.periods"] = "Choose at most 5 periods.";
  if (!TIME.test(p.quiet_hours.start)) errors["quiet_hours.start"] = "Enter a time like 22:00.";
  if (!TIME.test(p.quiet_hours.end)) errors["quiet_hours.end"] = "Enter a time like 08:00.";
  return errors;
}

/** The top-level fields that differ (the API replaces a nested object as a whole, so it's sent whole). */
export function changedPreferences(saved: TimeMachinePreferences, draft: TimeMachinePreferences): Partial<TimeMachinePreferences> {
  const out: Record<string, unknown> = {};
  for (const key of Object.keys(draft) as (keyof TimeMachinePreferences)[]) {
    if (JSON.stringify(draft[key]) !== JSON.stringify(saved[key])) out[key] = draft[key];
  }
  return out as Partial<TimeMachinePreferences>;
}

/** "09:00" for an hour. */
export function hourText(hour: number): string {
  return `${String(hour).padStart(2, "0")}:00`;
}

/** Whether `start`–`end` (HH:MM, wrapping past midnight; equal times are an empty window) holds `hour`:00. */
export function quietAt(hour: number, quiet: TimeMachinePreferences["quiet_hours"]): boolean {
  if (!quiet.enabled) return false;
  const at = hour * 60;
  const [sh, sm] = quiet.start.split(":").map(Number);
  const [eh, em] = quiet.end.split(":").map(Number);
  const start = sh * 60 + sm;
  const end = eh * 60 + em;
  if (start === end) return false;
  return start < end ? at >= start && at < end : at >= start || at < end;
}

// --- the server's `timemachine` settings group (administrators) -------------------------------------------------------

export interface TimeMachineServerSettings {
  enabled: boolean;
  max_concurrent_jobs: number;
  allow_sharing: boolean;
}

export const MAX_CONCURRENT_JOBS: readonly [number, number] = [1, 4];

export const serverSettingsApi = {
  get: () => api.get<TimeMachineServerSettings>("/settings/timemachine"),
  save: (value: TimeMachineServerSettings) => api.put<TimeMachineServerSettings>("/settings/timemachine", value),
};

export const serverSettingsKey = ["settings", "timemachine"] as const;

// --- exclusions ------------------------------------------------------------------------------------------------------

export type ExclusionKind = "track" | "artist" | "album" | "recording" | "range";
export type ExclusionReason = "hidden" | "excluded" | "missing_ignored";

export interface Exclusion {
  id: UUID;
  kind: ExclusionKind;
  reason: ExclusionReason;
  target_id: UUID | null;
  key: string | null;
  start: string | null;
  end: string | null;
  /** The name saved when it was made; absent while your restrictions hide the target. */
  label: string | null;
  status: "available" | "gone" | "hidden";
  created_at: ISODateTime;
}

export interface ExclusionIn {
  kind: ExclusionKind;
  id?: UUID;
  key?: string;
  /** A year (`2015`), a month (`2015-09`) or a day (`2015-09-01`). */
  start?: string;
  end?: string;
  reason?: ExclusionReason;
  title?: string;
  artist?: string;
}

export const EXCLUSION_KIND_LABELS: Record<ExclusionKind, string> = {
  track: "Track",
  artist: "Artist",
  album: "Album",
  recording: "Recording",
  range: "Dates",
};

export const EXCLUSION_REASON_LABELS: Record<ExclusionReason, string> = {
  excluded: "Left out of Time Machine",
  hidden: "Hidden from Time Machine",
  missing_ignored: "Ignored in missing recordings only",
};

export const exclusionsApi = {
  list: () => api.get<{ items: Exclusion[] }>("/timemachine/exclusions"),
  create: (body: ExclusionIn) => api.post<Exclusion>("/timemachine/exclusions", body),
  remove: (id: UUID) => api.delete<void>(`/timemachine/exclusions/${id}`),
};

export const exclusionKeys = { all: [...timeMachineKeys.all, "exclusions"] as const };

/** What an exclusion leaves out, in words. */
export function exclusionText(x: Pick<Exclusion, "kind" | "label" | "status" | "start" | "end">): string {
  if (x.status === "hidden") return `A ${EXCLUSION_KIND_LABELS[x.kind].toLowerCase()} your library restrictions hide`;
  const name = x.label ?? (x.kind === "range" && x.start ? (x.end && x.end !== x.start ? `${x.start} to ${x.end}` : x.start) : "Unnamed");
  return x.status === "gone" ? `${name} (no longer in your library)` : name;
}

const APPROX = /^\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$/;

/** Whether `text` is a date the exclusions take: a year, a month or a day. */
export function isApproxDate(text: string): boolean {
  return APPROX.test(text.trim());
}

// --- deleting all Time Machine data ----------------------------------------------------------------------------------

export const timeMachineDataApi = {
  remove: () => api.delete<JobAccepted>("/timemachine/data"),
};
