/**
 * Sonara Vault (Phase 40), W1: the checks the Vault settings page makes before sending: the server's ranges for the
 * `vault` settings group and its recovery passphrase rules. The server checks everything again.
 */
import { looksLikeTimeZone } from "@/lib/rewind/rewind";
import type { VaultSettings } from "./types";

/** The settings the form edits: everything but `protection`, which has its own section and endpoint. */
export type SettingsDraft = Omit<VaultSettings, "protection">;

/** Each whole-number setting's range, as `VaultSettings` in `services/settings.py` declares it. */
export const SETTING_RANGES = {
  max_concurrent_jobs: [1, 4],
  operation_points_days: [1, 3650],
  operation_point_max_age_min: [1, 24 * 60],
  recycle_bin_days: [1, 3650],
  revision_days: [1, 36500],
  revision_max_per_entity: [1, 10_000],
  revision_window_min: [0, 24 * 60],
  metadata_history_days: [0, 36500],
} as const satisfies Partial<Record<keyof SettingsDraft, readonly [number, number]>>;

export type RangedSetting = keyof typeof SETTING_RANGES;

export function settingsDraft(settings: VaultSettings): SettingsDraft {
  const rest: Partial<VaultSettings> = { ...settings };
  delete rest.protection;
  return rest as SettingsDraft;
}

/** What's wrong with the draft, by field; empty when it can be sent. */
export function settingsProblems(draft: SettingsDraft): Partial<Record<keyof SettingsDraft, string>> {
  const problems: Partial<Record<keyof SettingsDraft, string>> = {};
  const zone = draft.timezone.trim();
  if (!zone || zone.length > 64 || !looksLikeTimeZone(zone)) problems.timezone = "Enter a time zone such as Europe/Berlin or UTC.";
  for (const [key, [min, max]] of Object.entries(SETTING_RANGES) as [RangedSetting, readonly [number, number]][]) {
    const value = draft[key];
    if (!Number.isInteger(value) || value < min || value > max) problems[key] = `Enter a whole number from ${min.toLocaleString("en-US")} to ${max.toLocaleString("en-US")}.`;
  }
  return problems;
}

/** The body `PUT /vault/settings` takes: the draft over the settings as they are now (so `protection` is kept). */
export function settingsBody(current: VaultSettings, draft: SettingsDraft): VaultSettings {
  return { ...current, ...draft, timezone: draft.timezone.trim(), protection: current.protection };
}

export const PASSPHRASE_MIN = 12;
export const PASSPHRASE_MAX = 1024;
export const PASSPHRASE_DISTINCT = 6;

/** The recovery passphrase rules (`passphrase_problems` on the server), each with whether it's met. */
export function passphraseRules(passphrase: string, username: string | null | undefined): { id: string; label: string; met: boolean }[] {
  const name = (username ?? "").trim().toLowerCase();
  return [
    { id: "length", label: `At least ${PASSPHRASE_MIN} characters`, met: passphrase.length >= PASSPHRASE_MIN && passphrase.length <= PASSPHRASE_MAX },
    { id: "distinct", label: `At least ${PASSPHRASE_DISTINCT} different characters`, met: new Set(passphrase.toLowerCase()).size >= PASSPHRASE_DISTINCT },
    { id: "digits", label: "Not only digits", met: passphrase.length > 0 && !/^\d+$/.test(passphrase) },
    { id: "username", label: "Doesn’t contain your username", met: passphrase.length > 0 && !(name && passphrase.toLowerCase().includes(name)) },
  ];
}
