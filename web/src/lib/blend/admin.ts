/**
 * Sonara Blend (Phase 42), W1: what administrators of the server set and see: the settings group `blend`
 * (`GET/PUT /settings/blend`, which also works while Blend is off) and the administration list
 * (`GET /blends/administration`: that a Blend exists, whose it is and how big; nothing in it). Also how long the recycle
 * bin keeps a deleted Blend, in words (the days come from Vault's `recycleApi.retention`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";

/** The server's `blend` settings group (docs/API.md, "Blends", **Settings**). */
export interface BlendServerSettings {
  enabled: boolean;
  max_participants: number;
  max_tracks: number;
  max_blends_per_person: number;
  min_interval_hours: number;
  manual_cooldown_minutes: number;
  max_concurrent_jobs: number;
  refreshes_per_tick: number;
  snapshots_kept: number;
  allow_links: boolean;
  invitation_max_days: number;
  guests_enabled: boolean;
  guests_per_blend: number;
  guest_max_days: number;
  external_discovery: boolean;
  advanced_analysis: boolean;
  digest_frequency: "off" | "daily" | "weekly";
}

type NumberField = { [K in keyof BlendServerSettings]: BlendServerSettings[K] extends number ? K : never }[keyof BlendServerSettings];

/** Each number with its range, its words and what it's counted in (the server checks the same ranges). */
export const SERVER_NUMBERS: { key: NumberField; label: string; hint: string; min: number; max: number; unit?: string }[] = [
  { key: "max_participants", label: "People in one Blend", hint: "Guests included; viewers count too.", min: 2, max: 50 },
  { key: "max_tracks", label: "Tracks in a playlist", hint: "The longest playlist a Blend may ask for.", min: 10, max: 500 },
  { key: "max_blends_per_person", label: "Blends one person may own", hint: "Archived and ended ones don’t count.", min: 1, max: 200 },
  { key: "min_interval_hours", label: "Hours between automatic refreshes", hint: "Of one Blend.", min: 1, max: 168, unit: "h" },
  { key: "manual_cooldown_minutes", label: "Minutes between refreshes people ask for", hint: "0: no wait. After a failure people can always try again.", min: 0, max: 1440, unit: "min" },
  { key: "max_concurrent_jobs", label: "Blend jobs at once", hint: "Profiles, playlists and comparisons.", min: 1, max: 4 },
  { key: "refreshes_per_tick", label: "Scheduled refreshes started every 15 minutes", hint: "The oldest first.", min: 1, max: 100 },
  { key: "snapshots_kept", label: "Past playlists kept per Blend", hint: "Those marked to keep don’t count.", min: 5, max: 365 },
  { key: "invitation_max_days", label: "Days an invitation may work", hint: "For people and for links.", min: 1, max: 365, unit: "days" },
  { key: "guests_per_blend", label: "Guests in one Blend", hint: "They count towards the people in a Blend.", min: 1, max: 50 },
  { key: "guest_max_days", label: "Days a guest link may work", hint: "And how long its guests stay.", min: 1, max: 365, unit: "days" },
];

/** Problems by field, before asking the server. */
export function serverSettingsProblems(value: BlendServerSettings): Record<string, string> {
  const out: Record<string, string> = {};
  for (const n of SERVER_NUMBERS) {
    const v = value[n.key];
    if (!Number.isInteger(v) || v < n.min || v > n.max) out[n.key] = `Enter a whole number from ${n.min} to ${n.max}.`;
  }
  return out;
}

/** A Blend in the administrator's list. `owner` is null when the owner takes part without their name. */
export interface AdminBlend {
  id: UUID;
  name: string;
  owner: string | null;
  status: string;
  /** Participants and viewers. */
  participants: number;
  /** Past playlists. */
  snapshots: number;
  created_at: ISODateTime;
  last_generated_at: ISODateTime | null;
}

export const blendAdminApi = {
  settings: () => api.get<BlendServerSettings>("/settings/blend"),
  saveSettings: (value: BlendServerSettings) => api.put<BlendServerSettings>("/settings/blend", value),
  list: (cursor?: string | null) => api.get<{ items: AdminBlend[]; next_cursor: string | null }>("/blends/administration", { query: { cursor: cursor ?? undefined } }),
  remove: (id: UUID) => api.delete<void>(`/blends/administration/${id}`),
};

export const adminKeys = {
  settings: ["settings", "blend"] as const,
  list: blendKeys.administration,
};

/** "It goes to the recycle bin for 30 days." (without the days when they aren't known). */
export function binText(days: number | null | undefined): string {
  return days ? `It goes to the recycle bin for ${days.toLocaleString("en-US")} ${days === 1 ? "day" : "days"}, and can be restored from there.` : "It goes to the recycle bin, and can be restored from there.";
}
