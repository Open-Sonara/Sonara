/**
 * Sonara Insights (Phase 43): what the settings page offers: the server's `insights` settings group (`GET/PUT
 * /settings/insights`, which also works while Insights is off) in groups with words for every field, and the ranges of your
 * preferences. The server checks the same ranges. A setting whose pages aren't built (`needs`) isn't offered: it would do
 * nothing anyone can see.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { InsightsBuiltKey } from "./nav";
import type { InsightsPreferenceChanges, InsightsPreferences } from "./types";

/** Days; null: for good. */
export interface InsightsRetention {
  play_details: number | null;
  raw_plays: number | null;
  report_runs: number | null;
  sessions: number | null;
  offers: number;
  exports: number;
  metrics: number;
  acquisition: number;
  transfers: number | null;
}

export interface InsightsServerSettings {
  enabled: boolean;
  play_min_seconds: number;
  play_min_percent: number;
  complete_percent: number;
  query_timeout_s: number;
  query_rate_per_minute: number;
  max_dashboards: number;
  max_reports: number;
  max_exports: number;
  max_concurrent_jobs: number;
  public_sharing: boolean;
  link_max_days: number;
  meter_local_streams: boolean;
  diagnostics: boolean;
  record_offers: boolean;
  aggregation_interval_min: number;
  digest_frequency: "off" | "daily" | "weekly";
  completeness_drop_points: number;
  retention: InsightsRetention;
}

type KeysOf<T, V> = { [K in keyof T]: T[K] extends V ? K : never }[keyof T] & string;

interface Words {
  label: string;
  hint: string;
  /** Any of these has to be built. */
  needs?: readonly InsightsBuiltKey[];
}
export interface NumberSetting extends Words {
  type: "number";
  key: KeysOf<InsightsServerSettings, number>;
  min: number;
  max: number;
  unit?: string;
}
export interface SwitchSetting extends Words {
  type: "switch";
  key: Exclude<KeysOf<InsightsServerSettings, boolean>, "enabled">;
}
export interface ChoiceSetting extends Words {
  type: "choice";
  key: "digest_frequency";
  options: { value: InsightsServerSettings["digest_frequency"]; label: string }[];
}
export interface KeepSetting extends Words {
  type: "keep";
  key: keyof InsightsRetention;
  min: number;
  max: number;
  /** Can be kept for good (null). */
  forever: boolean;
}
export type ServerSetting = NumberSetting | SwitchSetting | ChoiceSetting | KeepSetting;

export interface ServerGroup {
  id: string;
  title: string;
  description: string;
  settings: readonly ServerSetting[];
}

export const SERVER_GROUPS: readonly ServerGroup[] = [
  {
    id: "plays",
    title: "What counts as a play",
    description: "For everyone on this server. A change counts for new plays only, and “How this is calculated” keeps saying what it was before.",
    settings: [
      { type: "number", key: "play_min_seconds", label: "Heard for at least", hint: "Or the share below, whichever comes first.", min: 1, max: 600, unit: "s" },
      { type: "number", key: "play_min_percent", label: "Or at least this share of the track", hint: "For short tracks.", min: 1, max: 100, unit: "%" },
      { type: "number", key: "complete_percent", label: "Completed from", hint: "The share of a track after which it counts as heard to the end.", min: 50, max: 100, unit: "%" },
    ],
  },
  {
    id: "counting",
    title: "Counting",
    description: "How much work Insights may do at once.",
    settings: [
      { type: "number", key: "query_timeout_s", label: "Longest wait for a number", hint: "What takes longer can be counted in the background.", min: 1, max: 120, unit: "s" },
      { type: "number", key: "query_rate_per_minute", label: "Questions a minute, per person", hint: "Numbers that were counted a moment ago don’t use any.", min: 5, max: 600 },
      { type: "number", key: "max_concurrent_jobs", label: "Background jobs at once", hint: "Such as large questions.", min: 1, max: 4 },
      { type: "number", key: "aggregation_interval_min", label: "Days and months are summed up every", hint: "Numbers are right in between too; they only take longer to count.", min: 15, max: 1440, unit: "min" },
    ],
  },
  {
    id: "making",
    title: "Dashboards, reports and exports",
    description: "Limits per person.",
    settings: [
      { type: "number", key: "max_dashboards", label: "Dashboards", hint: "One person may keep this many.", min: 1, max: 100, needs: ["dashboards"] },
      { type: "number", key: "max_reports", label: "Reports", hint: "One person may keep this many.", min: 1, max: 500, needs: ["reports"] },
      { type: "number", key: "max_exports", label: "Exports at once", hint: "One person may have this many in the making.", min: 1, max: 20, needs: ["exports"] },
    ],
  },
  {
    id: "sharing",
    title: "Sharing",
    description: "What can be seen without an account.",
    settings: [
      { type: "switch", key: "public_sharing", label: "Links anyone can open", hint: "People may show statistics they choose to anyone: with links, on a public page and as cards on other websites. Off: all of these stop working.", needs: ["shared"] },
      { type: "number", key: "link_max_days", label: "Links work for at most", hint: "Then they stop on their own.", min: 1, max: 3650, unit: "days", needs: ["shared"] },
    ],
  },
  {
    id: "measuring",
    title: "What is measured",
    description: "Nothing of this says who played what.",
    settings: [
      { type: "switch", key: "meter_local_streams", label: "Count the data of every stream", hint: "Off: nothing is counted on a server that only has folders of its own. With remote storage every stream is counted, because costs and allowances need it." },
      { type: "switch", key: "diagnostics", label: "Let players report problems", hint: "How long playing took to start, stalls and errors, added up per day, without the person or the track. People can turn it off for themselves." },
      { type: "switch", key: "record_offers", label: "Remember what was recommended", hint: "Which recommendations were offered, shown and chosen, for each person’s own statistics.", needs: ["discovery"] },
      { type: "number", key: "completeness_drop_points", label: "Tell when completeness drops by", hint: "Compared with the day before, as the event “Library completeness dropped” for workflows, webhooks and modules. 0: never.", min: 0, max: 100, unit: "points" },
    ],
  },
  {
    id: "notifications",
    title: "Notifications",
    description: "People choose for themselves; this is what they start with.",
    settings: [
      {
        type: "choice",
        key: "digest_frequency",
        label: "Achievements",
        hint: "For people who turned notifications about them on.",
        options: [
          { value: "off", label: "Each at once" },
          { value: "daily", label: "Together, once a day" },
          { value: "weekly", label: "Together, once a week" },
        ],
        needs: ["achievements"],
      },
    ],
  },
  {
    id: "retention",
    title: "How long data is kept",
    description: "For everyone on this server. What is older goes once a day, and stays gone if you keep things longer later. Totals don’t change: they’re kept as sums.",
    settings: [
      { type: "keep", key: "play_details", label: "Details of plays", hint: "Pauses, jumps and device names.", min: 30, max: 36500, forever: true, needs: ["retention"] },
      { type: "keep", key: "raw_plays", label: "Single plays", hint: "Their months are summed up first, so totals stay. Lists of plays, and which song was played at what hour, end there.", min: 400, max: 36500, forever: true, needs: ["retention"] },
      { type: "keep", key: "sessions", label: "Listening sessions", hint: "Only those of months without single plays: the others are worked out from the plays.", min: 90, max: 36500, forever: true, needs: ["retention"] },
      { type: "keep", key: "transfers", label: "Traffic per person", hint: "Whose traffic it was, and on which device. The server’s totals per day stay.", min: 30, max: 36500, forever: true, needs: ["retention"] },
      { type: "keep", key: "report_runs", label: "Finished reports", hint: "The report itself stays; its older editions go.", min: 7, max: 36500, forever: true, needs: ["retention"] },
      { type: "keep", key: "exports", label: "Exported files", hint: "They can be made again.", min: 1, max: 90, forever: false, needs: ["retention"] },
      { type: "keep", key: "offers", label: "Recommendations shown", hint: "Sums per day stay.", min: 30, max: 3650, forever: false, needs: ["retention"] },
      { type: "keep", key: "metrics", label: "Server measurements", hint: "Data sent, storage used, jobs.", min: 30, max: 36500, forever: false, needs: ["retention"] },
      { type: "keep", key: "acquisition", label: "Steps of downloads", hint: "Of finished downloads and imports, for the statistics about them.", min: 30, max: 36500, forever: false, needs: ["retention"] },
    ],
  },
];

/** The groups with something to set on this build. */
export function offeredGroups(built: (key: InsightsBuiltKey) => boolean, groups: readonly ServerGroup[] = SERVER_GROUPS): ServerGroup[] {
  return groups.map((g) => ({ ...g, settings: g.settings.filter((s) => !s.needs || s.needs.some((key) => built(key))) })).filter((g) => g.settings.length > 0);
}

const outside = (value: number | null, min: number, max: number) => value === null || !Number.isInteger(value) || value < min || value > max;

/** Problems by field (`retention.raw_plays`), before asking the server. */
export function serverProblems(value: InsightsServerSettings, groups: readonly ServerGroup[] = SERVER_GROUPS): Record<string, string> {
  const out: Record<string, string> = {};
  for (const setting of groups.flatMap((g) => g.settings)) {
    if (setting.type !== "number" && setting.type !== "keep") continue;
    const found = setting.type === "keep" ? value.retention[setting.key] : value[setting.key];
    if (setting.type === "keep" && setting.forever && found === null) continue;
    if (outside(found, setting.min, setting.max)) {
      out[setting.type === "keep" ? `retention.${setting.key}` : setting.key] = `Enter a whole number from ${setting.min.toLocaleString("en-US")} to ${setting.max.toLocaleString("en-US")}.`;
    }
  }
  return out;
}

export const serverSettingsKey = ["settings", "insights"] as const;

export const serverSettingsApi = {
  get: () => api.get<InsightsServerSettings>("/settings/insights"),
  save: (value: InsightsServerSettings) => api.put<InsightsServerSettings>("/settings/insights", value),
};

// --- your preferences ---------------------------------------------------------------------------------------------------

export const SESSION_GAP: readonly [number, number] = [5, 240];
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

const PREFERENCE_KEYS = [
  "enabled",
  "default_period",
  "diversity_score",
  "achievements",
  "achievement_notifications",
  "record_outcomes",
  "learn_from_outcomes",
  "diagnostics",
  "device_names",
  "share_plays_with_services",
  "quiet_hours",
  "session_gap_min",
  "week_starts",
] as const satisfies readonly (keyof InsightsPreferences)[];

/** Only what is different. */
export function preferenceChanges(before: InsightsPreferences, after: InsightsPreferences): InsightsPreferenceChanges {
  const out: Record<string, unknown> = {};
  for (const key of PREFERENCE_KEYS) if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) out[key] = after[key];
  return out as InsightsPreferenceChanges;
}

export function preferenceProblems(value: InsightsPreferences): Record<string, string> {
  const out: Record<string, string> = {};
  if (outside(value.session_gap_min, ...SESSION_GAP)) out.session_gap_min = `Enter a whole number from ${SESSION_GAP[0]} to ${SESSION_GAP[1]}.`;
  if (value.quiet_hours.enabled) {
    if (!TIME.test(value.quiet_hours.start)) out["quiet_hours.start"] = "Enter a time like 22:00.";
    if (!TIME.test(value.quiet_hours.end)) out["quiet_hours.end"] = "Enter a time like 08:00.";
  }
  return out;
}
