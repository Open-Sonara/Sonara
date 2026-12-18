/**
 * Sonara Vault (Phase 40): the policy editor's draft: a new policy's starting values, a policy's editable fields, the
 * body sent to the server (only the schedule keys its mode uses; empty numbers left out) and the checks made before
 * sending. The server checks every field again (`services/vault/policies.py`) and its field errors (`retention.daily`,
 * `schedule.time`…) are shown next to the matching field.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PolicyFields, PolicySchedule, ScheduleMode, VaultPolicy } from "./types";

export const RETENTION_COUNTS = ["last", "hourly", "daily", "weekly", "monthly", "yearly"] as const;

/** The categories each backup type may hold (the server's rule; a database backup also holds the configuration). */
export const TYPE_CATEGORIES: Record<string, readonly string[] | null> = {
  full: null,
  incremental: null,
  differential: null,
  metadata: ["database", "configuration", "secret_key"],
  configuration: ["configuration", "secret_key"],
  media: null,
};

export function emptyPolicy(): PolicyFields {
  return {
    name: "",
    description: null,
    enabled: true,
    needs_review: false,
    backup_type: "metadata",
    categories: ["database", "configuration"],
    library_root_ids: null,
    destination_ids: [],
    schedule: { mode: "daily", time: "03:00", timezone: null, jitter_s: 0, catch_up: true },
    full_every: {},
    encryption_required: false,
    compression: "auto",
    retention: { daily: 7, weekly: 4, monthly: 6, min_verified: 1 },
    verification: { sample_percent: 5 },
    restore_test: { scope: "metadata" },
    limits: {},
    priority: "normal",
    failure: { retries: 3, notify_after: 1, block_protected_operations: false },
    notify: { min_severity: "warning" },
    rpo_minutes: null,
    rto_minutes: null,
    protection_target: "none",
  };
}

export const POLICY_FIELD_KEYS: readonly (keyof PolicyFields)[] = Object.keys(emptyPolicy()) as (keyof PolicyFields)[];

/** A policy's editable fields (copies, so the draft can be changed freely). */
export function fromPolicy(policy: VaultPolicy): PolicyFields {
  const out = emptyPolicy();
  for (const key of POLICY_FIELD_KEYS) {
    const value = policy[key];
    (out as unknown as Record<string, unknown>)[key] = value !== null && typeof value === "object" ? structuredClone(value) : value;
  }
  return out;
}

function finite(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/** Modes that run at a time of day, and those on a day of a month. */
export const TIMED_MODES: ReadonlySet<ScheduleMode> = new Set<ScheduleMode>(["daily", "weekly", "monthly", "quarterly", "yearly"]);
export const DAY_OF_MONTH_MODES: ReadonlySet<ScheduleMode> = new Set<ScheduleMode>(["monthly", "quarterly", "yearly"]);

/** Only the keys a schedule mode uses (and empty numbers dropped), so the server checks what was meant. */
export function scheduleBody(schedule: PolicySchedule): PolicySchedule {
  const out: PolicySchedule = { mode: schedule.mode, timezone: schedule.timezone?.trim() || null, catch_up: schedule.catch_up ?? true };
  if (schedule.mode === "manual") return out;
  out.jitter_s = finite(schedule.jitter_s) ? schedule.jitter_s : 0;
  if (TIMED_MODES.has(schedule.mode)) out.time = schedule.time || "03:00";
  if (schedule.mode === "weekly") out.days = schedule.days?.length ? schedule.days : ["sun"];
  if (DAY_OF_MONTH_MODES.has(schedule.mode)) out.day_of_month = finite(schedule.day_of_month) ? schedule.day_of_month : 1;
  if (schedule.mode === "quarterly") out.month_of_quarter = finite(schedule.month_of_quarter) ? schedule.month_of_quarter : 1;
  if (schedule.mode === "yearly") out.month = finite(schedule.month) ? schedule.month : 1;
  if (schedule.mode === "hourly") out.minute = finite(schedule.minute) ? schedule.minute : 0;
  if (schedule.mode === "interval") out.every_minutes = finite(schedule.every_minutes) ? schedule.every_minutes : null;
  if (schedule.mode === "cron") out.cron = schedule.cron?.trim() ?? "";
  return out;
}

function compact<T extends object>(value: T): T {
  return Object.fromEntries(Object.entries(value as Record<string, unknown>).filter(([, v]) => v !== undefined && v !== null && !(typeof v === "number" && Number.isNaN(v)) && v !== "")) as T;
}

/** The body for `POST /vault/policies` or `PATCH /vault/policies/{id}` (every field). */
export function policyBody(draft: PolicyFields): PolicyFields {
  return {
    ...draft,
    name: draft.name.trim(),
    description: draft.description?.trim() || null,
    schedule: scheduleBody(draft.schedule),
    full_every: compact(draft.full_every),
    retention: compact(draft.retention),
    verification: compact(draft.verification),
    restore_test: compact(draft.restore_test),
    limits: compact({ ...draft.limits, currency: draft.limits.currency?.trim().toUpperCase() || undefined }),
    failure: compact(draft.failure),
    rpo_minutes: finite(draft.rpo_minutes) ? draft.rpo_minutes : null,
    rto_minutes: finite(draft.rto_minutes) ? draft.rto_minutes : null,
    library_root_ids: draft.library_root_ids?.length ? draft.library_root_ids : null,
  };
}

/** Problems the editor can tell before sending (field path → message); the server checks the rest. */
export function draftProblems(draft: PolicyFields): Record<string, string> {
  const problems: Record<string, string> = {};
  const name = draft.name.trim();
  if (!name || name.length > 100) problems.name = "Give the policy a name (up to 100 characters).";
  if (draft.categories.length === 0) problems.categories = "Choose at least one kind of data.";
  const allowed = TYPE_CATEGORIES[draft.backup_type];
  if (allowed && draft.categories.some((c) => !allowed.includes(c))) problems.categories = "This backup type can’t hold some of the chosen kinds of data.";
  if (draft.backup_type === "media" && !draft.categories.some((c) => !["database", "configuration", "secret_key"].includes(c)))
    problems.categories = "A media backup needs at least one kind of media.";
  if (draft.enabled && draft.destination_ids.length === 0) problems.destination_ids = "Choose at least one destination, or turn the policy off.";
  const counted = RETENTION_COUNTS.some((k) => {
    const value = draft.retention[k];
    return finite(value) && value !== 0;
  });
  const days = draft.retention.within_days;
  if (!counted && !(finite(days) && days > 0)) problems.retention = "Keep something: a number of points or a number of days.";
  if (draft.schedule.mode === "interval" && !finite(draft.schedule.every_minutes)) problems["schedule.every_minutes"] = "How many minutes between runs (15 to 10080).";
  if (draft.schedule.mode === "cron" && !draft.schedule.cron?.trim()) problems["schedule.cron"] = "Enter a cron expression with five fields, like 0 3 * * *.";
  if (draft.enabled && draft.needs_review) problems.enabled = "Mark the imported policy as reviewed before turning it on.";
  return problems;
}

/** Field errors from a 422 (`details.fields`), one message per field path. */
export function serverProblems(fields: Record<string, string[]>): Record<string, string> {
  return Object.fromEntries(Object.entries(fields).map(([key, messages]) => [key.replace(/^body\./, ""), messages.join(" ")]));
}
