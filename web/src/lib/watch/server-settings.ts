/**
 * Sonara Watch (Phase 37): the server's `watch` settings group (`GET`/`PUT /settings/watch`, for `acquisition.manage`
 * or `system.manage`). `PUT` replaces the whole group (keys left out go back to their defaults), so every save reads
 * the group again, merges only the keys it changes and writes the whole object back. The sections of the Watch
 * settings page share one query key for the group, so each sees the others' saves. Also the engine's keys (batched
 * detection, provider caps, refresh intervals, back-off, the follow cap and the enrollment threshold), which the
 * Automatic monitoring section edits for managers. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";

export type WatchSettingsGroup = Record<string, unknown>;

export const watchServerSettingsKey = ["settings", "watch"] as const;

export const watchServerSettingsApi = {
  get: () => api.get<WatchSettingsGroup>("/settings/watch"),
  /** Merge `changes` into the group as it is now on the server and save the whole group. */
  save: async (changes: WatchSettingsGroup) => {
    const current = await api.get<WatchSettingsGroup>("/settings/watch");
    return api.put<WatchSettingsGroup>("/settings/watch", { ...current, ...changes });
  },
};

// --- the engine's keys (server: services/settings.py `WatchSettings`) ----------------------------------------------

export type EngineNumberKey =
  | "batch_detection_days"
  | "interval_due_hours"
  | "due_window_days"
  | "interval_near_hours"
  | "near_days"
  | "interval_far_hours"
  | "active_days"
  | "interval_inactive_hours"
  | "jitter_pct"
  | "backoff_min_minutes"
  | "backoff_max_hours"
  | "max_followed_artists_per_user"
  | "enrollment_confirm_over";

export interface EngineNumberSetting {
  key: EngineNumberKey;
  label: string;
  hint: string;
  min: number;
  max: number;
  /** The server's default, shown when the group has no value. */
  fallback: number;
  suffix?: string;
}

/** The numbers, in the order and groups the form shows them; ranges match the server's. */
export const ENGINE_NUMBER_SETTINGS: Record<"batch" | "intervals" | "failures" | "people", readonly EngineNumberSetting[]> = {
  batch: [{ key: "batch_detection_days", label: "Look back and ahead", hint: "Days before and after today (1–90).", min: 1, max: 90, fallback: 30, suffix: "days" }],
  intervals: [
    { key: "interval_due_hours", label: "Around a release date", hint: "1–48 hours.", min: 1, max: 48, fallback: 4, suffix: "hours" },
    { key: "due_window_days", label: "Around means within", hint: "Days of the release date (0–14).", min: 0, max: 14, fallback: 3, suffix: "days" },
    { key: "interval_near_hours", label: "With a release coming soon", hint: "2–168 hours.", min: 2, max: 168, fallback: 24, suffix: "hours" },
    { key: "near_days", label: "Soon means within", hint: "Days (1–365).", min: 1, max: 365, fallback: 30, suffix: "days" },
    { key: "interval_far_hours", label: "Active artists", hint: "6–720 hours.", min: 6, max: 720, fallback: 168, suffix: "hours" },
    { key: "active_days", label: "Active means a release within", hint: "Days (7–3650).", min: 7, max: 3650, fallback: 180, suffix: "days" },
    { key: "interval_inactive_hours", label: "Everyone else", hint: "24–2160 hours.", min: 24, max: 2160, fallback: 336, suffix: "hours" },
    { key: "jitter_pct", label: "Spread checks by up to", hint: "So they don’t all happen at once (0–50 %).", min: 0, max: 50, fallback: 15, suffix: "%" },
  ],
  failures: [
    { key: "backoff_min_minutes", label: "First wait after a failure", hint: "Also how long a provider that answers “too many requests” is left alone (5–1440 minutes).", min: 5, max: 1440, fallback: 60, suffix: "minutes" },
    { key: "backoff_max_hours", label: "Longest wait", hint: "Waits double up to this (1–720 hours); the last verified catalog data is kept meanwhile.", min: 1, max: 720, fallback: 168, suffix: "hours" },
  ],
  people: [
    { key: "max_followed_artists_per_user", label: "Followed artists per person", hint: "0: nobody can follow artists (0–100000).", min: 0, max: 100000, fallback: 500 },
    { key: "enrollment_confirm_over", label: "Ask first when automatic monitoring would start more than", hint: "Artists in one run; above it they’re proposed in the Discovery Inbox. 0: always ask (0–1000).", min: 0, max: 1000, fallback: 10, suffix: "artists" },
  ],
};

const ALL_NUMBERS = Object.values(ENGINE_NUMBER_SETTINGS).flat();

/** Daily requests a provider may get (the map's values). */
export const PROVIDER_CAP_MAX = 86400;
const PROVIDER_KEY = /^[a-z][a-z0-9_]{1,23}$/;

export interface EngineDraft {
  batch_detection: boolean;
  numbers: Record<EngineNumberKey, number>;
  /** Provider id → its daily cap as typed; "" = no cap of its own (only the total). */
  caps: Record<string, string>;
}

/** The draft from the group as the server sent it, with a row for each provider the server knows (`providers`). */
export function engineDraftFrom(group: WatchSettingsGroup | undefined, providers: readonly string[] = []): EngineDraft {
  const numbers = Object.fromEntries(
    ALL_NUMBERS.map((s) => {
      const value = group?.[s.key];
      return [s.key, typeof value === "number" ? value : s.fallback];
    }),
  ) as Record<EngineNumberKey, number>;
  const map = group?.provider_requests_per_day;
  const stored = map && typeof map === "object" ? (map as Record<string, unknown>) : {};
  const caps: Record<string, string> = {};
  for (const id of [...new Set([...Object.keys(stored), ...providers.filter((p) => PROVIDER_KEY.test(p))])].sort()) {
    caps[id] = typeof stored[id] === "number" ? String(stored[id]) : "";
  }
  return { batch_detection: group?.batch_detection !== false, numbers, caps };
}

/** What the server would refuse, by key (`caps.<provider>` for a provider's cap). */
export function engineProblems(draft: EngineDraft): Record<string, string> {
  const problems: Record<string, string> = {};
  for (const s of ALL_NUMBERS) {
    const n = draft.numbers[s.key];
    if (!Number.isInteger(n) || n < s.min || n > s.max) problems[s.key] = `A whole number from ${s.min} to ${s.max}.`;
  }
  const n = draft.numbers;
  const ordered = (key: EngineNumberKey, message: string, ok: boolean) => {
    if (!problems[key] && !ok) problems[key] = message;
  };
  // The server keeps the intervals in order: around a release ≤ coming soon ≤ active ≤ everyone else.
  ordered("interval_near_hours", "Can’t be shorter than the interval around a release date.", n.interval_due_hours <= n.interval_near_hours);
  ordered("interval_far_hours", "Can’t be shorter than the interval with a release coming soon.", n.interval_near_hours <= n.interval_far_hours);
  ordered("interval_inactive_hours", "Can’t be shorter than the interval for active artists.", n.interval_far_hours <= n.interval_inactive_hours);
  ordered("backoff_max_hours", "Can’t be shorter than the first wait.", n.backoff_min_minutes <= n.backoff_max_hours * 60);
  for (const [id, text] of Object.entries(draft.caps)) {
    if (text.trim() === "") continue;
    const cap = Number(text);
    if (!/^\d+$/.test(text.trim()) || cap > PROVIDER_CAP_MAX) problems[`caps.${id}`] = `Empty, or a whole number from 0 to ${PROVIDER_CAP_MAX}.`;
  }
  return problems;
}

/** The engine's keys to merge into the group (a provider left empty is dropped from the map: only the total applies). */
export function engineChanges(draft: EngineDraft): WatchSettingsGroup {
  const caps: Record<string, number> = {};
  for (const [id, text] of Object.entries(draft.caps)) if (text.trim() !== "") caps[id] = Number(text);
  return { batch_detection: draft.batch_detection, ...draft.numbers, provider_requests_per_day: caps };
}

/** Whether the draft differs from what was saved. */
export function engineDirty(draft: EngineDraft, saved: EngineDraft): boolean {
  return JSON.stringify(engineChanges(draft)) !== JSON.stringify(engineChanges(saved));
}
