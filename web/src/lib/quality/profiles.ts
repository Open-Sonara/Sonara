/**
 * Sonara Quality (Phase 36), QP: quality profiles, assignments, a recording's quality status and the `quality`
 * settings group: the client, types, query keys and the pure helpers the pages use (labels, the tier editor's moves,
 * checks that mirror the server's). Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { qualityKeys, qualityQuery } from "./api";
import type { Compliance, IntegrityLevel, Provenance, TierKind } from "./types";

const enc = encodeURIComponent;

// --- types --------------------------------------------------------------------------------------------------------

export const FALLBACK_MODES = ["strict", "acceptable", "temporary", "ask", "best_available", "existing_only"] as const;
export type FallbackMode = (typeof FALLBACK_MODES)[number];
export const MONITORING_POLICIES = ["until_preferred", "stop_on_acceptable", "preferred_mastering", "significant_only", "never"] as const;
export type MonitoringPolicy = (typeof MONITORING_POLICIES)[number];
export const INTEGRITY_MINIMUMS = ["any", "not_failed", "verified", "decoded"] as const;
export type IntegrityMinimum = (typeof INTEGRITY_MINIMUMS)[number];
export const AUTHENTICITY_MINIMUMS = ["any", "not_suspected", "no_indicators"] as const;
export type AuthenticityMinimum = (typeof AUTHENTICITY_MINIMUMS)[number];
export const REPLACEMENTS = ["keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup", "never_replace", "replace_without_backup"] as const;
export type Replacement = (typeof REPLACEMENTS)[number];
export type ProfileSource = "track" | "album" | "artist" | "genre" | "library_root" | "server" | "collection" | "personal";
export type AssignmentTarget = "server" | "library_root" | "genre" | "artist" | "album" | "track" | "collection";

export interface TierRule {
  codecs: string[];
  lossless: boolean | null;
  verified: boolean;
  min_bitrate_kbps: Record<string, number>;
  min_sample_rate_hz: number | null;
  max_sample_rate_hz: number | null;
  min_bit_depth: number | null;
  max_bit_depth: number | null;
  min_channels: number | null;
  max_channels: number | null;
  max_size_mb: number | null;
}

export interface Tier {
  key: string;
  label: string;
  kind: TierKind;
  rules: TierRule[];
}

export interface QualityProfileSettings {
  tiers: Tier[];
  fallback: { mode: FallbackMode; minimum_tier: string | null };
  monitoring: { enabled: boolean; policy: MonitoringPolicy; target_tier: string | null; max_attempts: number | null };
  improvement: { min_tier_steps: number; bitrate_step_pct: number | null; integrity: boolean; compatibility: boolean; require_approval: boolean };
  mastering: { preference: "keep_current" | "original" | "remastered" | "any"; cross_mastering: "ask" | "never" };
  integrity_min: IntegrityMinimum;
  authenticity_min: AuthenticityMinimum;
  replacement: Replacement | null;
  retention: { policy: string | null; days: number | null; keep_versions: number | null; protection: "protected" | "standard" | null };
}

export interface Reliance {
  key: string;
  label: string;
  on: boolean;
}

export interface QualityProfile {
  id: UUID;
  name: string;
  description: string | null;
  scope: "personal" | "system";
  origin: "user" | "official" | "template" | "import" | "registry";
  official_key: string | null;
  official: boolean;
  needs_review: boolean;
  reviewed_at: string | null;
  editable: boolean;
  version: number;
  owner_id: UUID | null;
  settings: QualityProfileSettings;
  used_by: number;
  relies_on: Reliance[];
  created_at: string;
  updated_at: string;
}

export interface CodecOption {
  key: string;
  label: string;
  lossless: boolean;
  guideline_kbps: number | null;
}

export interface ProfileOptions {
  codecs: CodecOption[];
  tier_kinds: TierKind[];
  fallback_modes: FallbackMode[];
  monitoring_policies: MonitoringPolicy[];
  integrity_minimums: IntegrityMinimum[];
  authenticity_minimums: AuthenticityMinimum[];
  mastering_preferences: string[];
  replacements: Replacement[];
  retentions: string[];
  can_manage: boolean;
  replace_without_backup_allowed: boolean;
  max_tiers: number;
  max_rules: number;
}

export interface ProfileList {
  items: QualityProfile[];
  personal_profile_id: UUID | null;
  default_settings: QualityProfileSettings;
  options: ProfileOptions;
}

export interface ReviewItem {
  field: string;
  message: string;
}

export interface ImportResult {
  profile: QualityProfile;
  review: { needs_review: boolean; turned_off: ReviewItem[]; stripped: ReviewItem[]; limited: ReviewItem[]; ignored: ReviewItem[] };
}

export interface PortableQualityProfile {
  format: "sonara.quality_profile";
  version: number;
  name: string;
  description: string | null;
  settings: QualityProfileSettings;
}

export interface PreviewResult {
  counts: Record<"preferred" | "acceptable" | "temporary" | "below_minimum" | "not_assessable" | "unavailable", number>;
  tiers: { key: string; label: string; kind: TierKind; count: number }[];
  not_assessable: number;
  not_assessable_reasons: { code: string; count: number; example: string }[];
  sampled: number;
  total: number;
}

export interface Assignment {
  id: UUID;
  profile_id: UUID;
  profile_name: string | null;
  target_kind: AssignmentTarget;
  target_id: UUID | null;
  target_name: string | null;
  priority: number;
  assigned_by_id: UUID | null;
  created_at: string;
}

export interface EffectiveProfile {
  profile_id: UUID | null;
  name: string | null;
  version: number | null;
  source: ProfileSource | null;
  shared: boolean;
  limited: string[];
}

export interface TierRef {
  key: string;
  label: string;
  kind: TierKind;
  rank: number;
}

export interface Dimension {
  key: string;
  state: "pass" | "warning" | "fail" | "unknown" | "not_applicable";
  provenance: Provenance;
  reasons: string[];
  codes: string[];
}

export interface TrackProfileRef {
  id: UUID;
  name: string | null;
  version: number | null;
  source: ProfileSource | null;
  shared: boolean;
  limited: string[];
  official_key: string | null;
  scope: string | null;
}

export interface TrackQuality {
  track_id: UUID;
  profile: TrackProfileRef | null;
  status: {
    assessed_audio_file_id: UUID | null;
    assessed_file: Record<string, unknown> | null;
    compliance: Compliance;
    temporary: boolean;
    accepted_permanently: boolean;
    accepted_at: string | null;
    accepted_by_id: UUID | null;
    monitoring: string;
    upgrade_available: boolean;
    pinned_mastering: string | null;
    assessed_at: string | null;
    dirty: boolean;
  };
  tier: TierRef | null;
  desired: TierRef | null;
  compliance: Compliance;
  assessable: boolean;
  reasons: string[];
  dimensions: Dimension[];
  fallback_mode: FallbackMode | null;
  needs_approval: boolean;
  approval: { at: string; by_id: UUID | null } | null;
  personal: {
    profile: TrackProfileRef | null;
    audio_file_id: UUID | null;
    tier: TierRef | null;
    desired: TierRef | null;
    compliance: Compliance;
    assessable: boolean;
    reasons: string[];
    dimensions: Dimension[];
  } | null;
  actions: { accept: boolean; undo_accept: boolean; approve: boolean; assign: boolean };
}

export interface ProfileBody {
  name: string;
  description?: string | null;
  scope?: "personal" | "system";
  settings: QualityProfileSettings;
}

// --- client -------------------------------------------------------------------------------------------------------

export const qualityProfilesApi = {
  list: () => api.get<ProfileList>("/quality/profiles"),
  get: (id: UUID) => api.get<QualityProfile>(`/quality/profiles/${enc(id)}`),
  create: (body: ProfileBody) => api.post<QualityProfile>("/quality/profiles", body),
  update: (id: UUID, body: Partial<ProfileBody>) => api.patch<QualityProfile>(`/quality/profiles/${enc(id)}`, body),
  remove: (id: UUID) => api.delete<void>(`/quality/profiles/${enc(id)}`),
  copy: (id: UUID, body: { name?: string; scope?: "personal" | "system" } = {}) => api.post<QualityProfile>(`/quality/profiles/${enc(id)}/copy`, body),
  review: (id: UUID) => api.post<QualityProfile>(`/quality/profiles/${enc(id)}/review`),
  exportFile: (id: UUID) => api.get<PortableQualityProfile>(`/quality/profiles/${enc(id)}/export`),
  importFile: (content: unknown, name?: string) => api.post<ImportResult>("/quality/profiles/import", { content, name: name || undefined }),
  preview: (settings: QualityProfileSettings, sample?: number) => api.post<PreviewResult>("/quality/profiles/preview", { settings, sample }),
  personal: () => api.get<{ profile: QualityProfile | null }>("/quality/personal-profile"),
  setPersonal: (profileId: UUID | null) => api.put<{ profile: QualityProfile | null }>("/quality/personal-profile", { profile_id: profileId }),
  assignments: (params: { target_kind?: AssignmentTarget; target_id?: UUID; profile_id?: UUID } = {}) => api.get<{ items: Assignment[] }>(`/quality/assignments${qualityQuery(params)}`),
  assign: (body: { target_kind: AssignmentTarget; target_id?: UUID | null; profile_id: UUID | null; priority?: number }) => api.put<Assignment | null>("/quality/assignments", body),
  unassign: (id: UUID) => api.delete<void>(`/quality/assignments/${enc(id)}`),
  effective: (trackIds: UUID[]) => api.get<Record<UUID, EffectiveProfile>>(`/quality/effective${qualityQuery({ track_id: trackIds })}`),
  track: (trackId: UUID) => api.get<TrackQuality>(`/tracks/${enc(trackId)}/quality`),
  setTrackProfile: (trackId: UUID, profileId: UUID | null) => api.put<TrackQuality>(`/tracks/${enc(trackId)}/quality/profile`, { profile_id: profileId }),
  acceptFallback: (trackId: UUID, permanent = true) => api.post<TrackQuality>(`/tracks/${enc(trackId)}/quality/accept-fallback`, { permanent }),
  approveFallback: (trackId: UUID) => api.post<TrackQuality>(`/tracks/${enc(trackId)}/quality/approve-fallback`),
};

/** Query keys, under `["quality"]` so a reconnect refreshes them (the Flow picker's list lives beside them). */
export const qualityProfileKeys = {
  all: [...qualityKeys.all, "profiles"] as const,
  list: [...qualityKeys.all, "profiles", "list"] as const,
  assignments: [...qualityKeys.all, "profiles", "assignments"] as const,
  preview: (settings: QualityProfileSettings) => [...qualityKeys.all, "profiles", "preview", settings] as const,
};

// --- labels -------------------------------------------------------------------------------------------------------

export const TIER_KIND_LABELS: Record<TierKind, string> = {
  preferred: "Preferred",
  acceptable: "Acceptable",
  temporary: "Temporary fallback",
  emergency: "Emergency fallback",
  rejected: "Rejected",
};

export const TIER_KIND_HINTS: Record<TierKind, string> = {
  preferred: "What you want. Reaching it is the goal.",
  acceptable: "Good enough to keep for good.",
  temporary: "Kept until something better arrives.",
  emergency: "Better than nothing, still a temporary fallback.",
  rejected: "Never counts, even as a fallback.",
};

export const COMPLIANCE_LABELS: Record<Compliance, string> = {
  preferred: "Preferred",
  acceptable: "Acceptable",
  temporary: "Temporary fallback",
  below_minimum: "Below the minimum",
  not_assessable: "Not assessable",
  unavailable: "Unavailable",
  no_profile: "No profile",
};

export const COMPLIANCE_TONES: Record<Compliance, "good" | "warning" | "bad" | "neutral"> = {
  preferred: "good",
  acceptable: "good",
  temporary: "warning",
  below_minimum: "bad",
  not_assessable: "neutral",
  unavailable: "bad",
  no_profile: "neutral",
};

export const FALLBACK_MODE_LABELS: Record<FallbackMode, { label: string; description: string }> = {
  strict: { label: "Strict", description: "Only preferred tiers count. Anything else is below the minimum." },
  acceptable: { label: "Accept acceptable", description: "Preferred and acceptable tiers count; fallbacks don’t." },
  temporary: { label: "Temporary fallbacks", description: "Temporary and emergency tiers count as fallbacks kept until something better arrives." },
  ask: { label: "Ask before a fallback", description: "Like temporary fallbacks, but a quality manager approves each one." },
  best_available: { label: "Best available", description: "The best version that exists counts." },
  existing_only: { label: "Keep what’s owned", description: "Owned files stay; only a file at the desired tier is an improvement." },
};

export const MONITORING_POLICY_LABELS: Record<MonitoringPolicy, string> = {
  until_preferred: "Until the desired tier is reached",
  stop_on_acceptable: "Stop once acceptable",
  preferred_mastering: "Until the preferred mastering is found",
  significant_only: "Only for significant improvements",
  never: "Never",
};

export const INTEGRITY_LABELS: Record<IntegrityMinimum, string> = {
  any: "Any (even a failed check)",
  not_failed: "Not known to be damaged",
  verified: "Checked at least once",
  decoded: "Checked by decoding",
};

export const AUTHENTICITY_LABELS: Record<AuthenticityMinimum, string> = {
  any: "Any",
  not_suspected: "A likely transcode doesn’t count as lossless",
  no_indicators: "Analysed, with no sign of a lossy source",
};

export const REPLACEMENT_LABELS: Record<Replacement, string> = {
  keep_both: "Keep both",
  replace_with_backup: "Replace, keeping a backup",
  replace_after_retention: "Replace after the retention period",
  manual_cleanup: "Replace, clean up by hand",
  never_replace: "Never replace",
  replace_without_backup: "Replace without a backup",
};

export const SOURCE_LABELS: Record<ProfileSource, string> = {
  track: "this recording",
  album: "its album",
  artist: "its artist",
  genre: "its genre",
  library_root: "its library folder",
  server: "the server default",
  collection: "a collection",
  personal: "your own choice",
};

export const DIMENSION_LABELS: Record<string, string> = {
  encoding: "Encoding",
  integrity: "Integrity",
  authenticity: "Authenticity",
  mastering: "Mastering",
  compatibility: "Compatibility",
  profile: "Profile",
  storage: "Storage",
};

export const PROVENANCE_LABELS: Record<Provenance, string> = {
  measured: "measured",
  claimed: "claimed",
  estimated: "estimated",
  unknown: "unknown",
};

/** The plain sentence a recording's Quality section starts with. */
export function sourceSentence(profile: Pick<TrackProfileRef, "name" | "source"> | null): string {
  if (!profile?.name) return "No quality profile applies to this recording.";
  return `“${profile.name}”, from ${profile.source ? SOURCE_LABELS[profile.source] : "the server"}.`;
}

// --- the tier editor ----------------------------------------------------------------------------------------------

export const TIER_KEY = /^[a-z0-9][a-z0-9_-]{0,31}$/;

export function blankRule(): TierRule {
  return {
    codecs: [],
    lossless: null,
    verified: false,
    min_bitrate_kbps: {},
    min_sample_rate_hz: null,
    max_sample_rate_hz: null,
    min_bit_depth: null,
    max_bit_depth: null,
    min_channels: null,
    max_channels: null,
    max_size_mb: null,
  };
}

/** A key derived from the label, unique among the tiers (`tier`, `tier-2` …). */
export function tierKey(label: string, tiers: readonly Pick<Tier, "key">[], current?: string): string {
  const base =
    label
      .toLowerCase()
      .normalize("NFKD")
      .replace(/[^\w\s-]/g, "")
      .trim()
      .replace(/[\s_]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 28) || "tier";
  const taken = new Set(tiers.map((t) => t.key).filter((k) => k !== current));
  if (!taken.has(base)) return base;
  for (let n = 2; ; n++) if (!taken.has(`${base}-${n}`)) return `${base}-${n}`;
}

export function blankTier(tiers: readonly Tier[]): Tier {
  const label = `Tier ${tiers.length + 1}`;
  return { key: tierKey(label, tiers), label, kind: tiers.length === 0 ? "preferred" : "acceptable", rules: [blankRule()] };
}

/** The list with one item moved by `delta` places (clamped); the same list when it can't move. */
export function moveItem<T>(items: readonly T[], index: number, delta: number): T[] {
  const target = Math.max(0, Math.min(items.length - 1, index + delta));
  if (index < 0 || index >= items.length || target === index) return [...items];
  const next = [...items];
  const [item] = next.splice(index, 1);
  next.splice(target, 0, item);
  return next;
}

/**
 * Where a dragged item lands: the number of other items whose middle is above the pointer (`mids` are the items'
 * vertical middles in list order, `from` the dragged item's index).
 */
export function dropIndex(pointerY: number, mids: readonly number[], from: number): number {
  let index = 0;
  mids.forEach((mid, i) => {
    if (i !== from && pointerY > mid) index++;
  });
  return index;
}

function codecName(key: string, codecs?: readonly CodecOption[]): string {
  return codecs?.find((c) => c.key === key)?.label ?? key.toUpperCase();
}

function hz(value: number): string {
  return `${Number((value / 1000).toFixed(1))} kHz`;
}

/** One rule in words: "FLAC or ALAC, lossless" / "Opus ≥ 128 kbps or MP3 ≥ 256 kbps" / "Anything". */
export function ruleSummary(rule: TierRule, codecs?: readonly CodecOption[]): string {
  const parts: string[] = [];
  const floors = rule.min_bitrate_kbps ?? {};
  if (rule.codecs.length) {
    parts.push(rule.codecs.map((c) => (floors[c] ? `${codecName(c, codecs)} ≥ ${floors[c]} kbps` : codecName(c, codecs))).join(" or "));
  } else {
    const floorText = Object.entries(floors).map(([c, k]) => `${codecName(c, codecs)} ≥ ${k} kbps`);
    if (floorText.length) parts.push(floorText.join(", "));
  }
  if (rule.verified) parts.push("verified lossless");
  else if (rule.lossless === true) parts.push("lossless");
  else if (rule.lossless === false) parts.push("lossy");
  if (rule.min_sample_rate_hz) parts.push(`≥ ${hz(rule.min_sample_rate_hz)}`);
  if (rule.max_sample_rate_hz) parts.push(`≤ ${hz(rule.max_sample_rate_hz)}`);
  if (rule.min_bit_depth) parts.push(`≥ ${rule.min_bit_depth}-bit`);
  if (rule.max_bit_depth) parts.push(`≤ ${rule.max_bit_depth}-bit`);
  if (rule.min_channels) parts.push(`≥ ${rule.min_channels} channels`);
  if (rule.max_channels) parts.push(`≤ ${rule.max_channels} channels`);
  if (rule.max_size_mb) parts.push(`≤ ${rule.max_size_mb} MB`);
  return parts.length ? parts.join(", ") : "Anything";
}

/** Settings with unfinished numbers (NaN from an empty field) turned into "not set" and floors kept to the rule's codecs. */
export function cleanSettings(settings: QualityProfileSettings): QualityProfileSettings {
  const num = (v: number | null | undefined) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  return {
    ...settings,
    tiers: settings.tiers.map((t) => ({
      ...t,
      label: t.label.trim(),
      rules: t.rules.map((r) => {
        const floors: Record<string, number> = {};
        for (const [codec, kbps] of Object.entries(r.min_bitrate_kbps ?? {})) {
          if (typeof kbps === "number" && Number.isFinite(kbps) && (r.codecs.length === 0 || r.codecs.includes(codec))) floors[codec] = kbps;
        }
        return {
          ...r,
          min_bitrate_kbps: floors,
          min_sample_rate_hz: num(r.min_sample_rate_hz),
          max_sample_rate_hz: num(r.max_sample_rate_hz),
          min_bit_depth: num(r.min_bit_depth),
          max_bit_depth: num(r.max_bit_depth),
          min_channels: num(r.min_channels),
          max_channels: num(r.max_channels),
          max_size_mb: num(r.max_size_mb),
        };
      }),
    })),
    monitoring: { ...settings.monitoring, max_attempts: num(settings.monitoring.max_attempts) },
    improvement: { ...settings.improvement, bitrate_step_pct: num(settings.improvement.bitrate_step_pct), min_tier_steps: num(settings.improvement.min_tier_steps) ?? 1 },
  };
}

/** Problems the server would refuse, keyed by path (`tiers.0.key`), checked before saving. */
export function settingsProblems(settings: QualityProfileSettings, codecs?: readonly CodecOption[]): Record<string, string> {
  const problems: Record<string, string> = {};
  const lossless = new Set((codecs ?? []).filter((c) => c.lossless).map((c) => c.key));
  if (settings.tiers.length === 0) problems.tiers = "Add at least one tier.";
  const seen = new Set<string>();
  settings.tiers.forEach((tier, i) => {
    if (!tier.label.trim()) problems[`tiers.${i}.label`] = "Enter a name.";
    if (!TIER_KEY.test(tier.key)) problems[`tiers.${i}.key`] = "Lower-case letters, digits, - and _ (up to 32).";
    else if (seen.has(tier.key)) problems[`tiers.${i}.key`] = "Another tier has this key.";
    seen.add(tier.key);
    if (tier.rules.length === 0) problems[`tiers.${i}.rules`] = "Add at least one rule.";
    tier.rules.forEach((rule, j) => {
      const at = `tiers.${i}.rules.${j}`;
      for (const [low, high, what] of [
        ["min_sample_rate_hz", "max_sample_rate_hz", "sample rate"],
        ["min_bit_depth", "max_bit_depth", "bit depth"],
        ["min_channels", "max_channels", "channels"],
      ] as const) {
        const a = rule[low];
        const b = rule[high];
        if (typeof a === "number" && typeof b === "number" && a > b) problems[`${at}.${low}`] = `The minimum ${what} is above the maximum.`;
      }
      if (rule.verified && rule.lossless === false) problems[`${at}.verified`] = "Verified lossless needs lossless audio.";
      if (lossless.size && rule.codecs.length && rule.codecs.every((c) => lossless.has(c)) && rule.lossless === false) problems[`${at}.lossless`] = "These formats are all lossless.";
      if (lossless.size && rule.codecs.length && rule.codecs.every((c) => !lossless.has(c)) && (rule.lossless === true || rule.verified)) problems[`${at}.lossless`] = "These formats are all lossy.";
    });
  });
  const usable = settings.tiers.filter((t) => t.kind !== "rejected").map((t) => t.key);
  if (settings.tiers.length && usable.length === 0) problems.tiers = "At least one tier must accept audio (not rejected).";
  const minimum = settings.fallback.minimum_tier;
  const target = settings.monitoring.target_tier;
  if (minimum && !usable.includes(minimum)) problems["fallback.minimum_tier"] = "Choose one of the profile’s tiers that accepts audio.";
  if (target && !usable.includes(target)) problems["monitoring.target_tier"] = "Choose one of the profile’s tiers that accepts audio.";
  const keys = settings.tiers.map((t) => t.key);
  if (minimum && target && keys.indexOf(target) > keys.indexOf(minimum)) problems["monitoring.target_tier"] = "The desired tier must be at or above the minimum tier.";
  return problems;
}

/** The server's 422 field names (`settings.tiers.0.key`) as editor paths (`tiers.0.key`). */
export function profileFieldErrors(fields: Record<string, string[]>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, messages] of Object.entries(fields)) {
    const path = key.replace(/^(body\.)?(settings\.|content\.settings\.)/, "");
    if (messages[0] && !out[path]) out[path] = messages[0];
  }
  return out;
}

/** The tier the profile wants (its target, else its first preferred tier). */
export function desiredTier(settings: QualityProfileSettings): Tier | undefined {
  return settings.tiers.find((t) => t.key === settings.monitoring.target_tier) ?? settings.tiers.find((t) => t.kind === "preferred") ?? settings.tiers[0];
}

/** A short line under a profile's name: its tiers and fallback mode. */
export function profileSummary(profile: Pick<QualityProfile, "settings">): string {
  const tiers = profile.settings.tiers.filter((t) => t.kind !== "rejected");
  const names = tiers.map((t) => t.label).join(" → ");
  return `${names} · ${FALLBACK_MODE_LABELS[profile.settings.fallback.mode].label}`;
}

/** Honest preview lines: each count with its share of the sample (not assessable counted apart). */
export function previewLines(preview: PreviewResult): { key: keyof PreviewResult["counts"]; label: string; count: number; percent: number }[] {
  const order: (keyof PreviewResult["counts"])[] = ["preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable"];
  const total = preview.sampled || 1;
  return order.map((key) => ({ key, label: COMPLIANCE_LABELS[key], count: preview.counts[key] ?? 0, percent: Math.round(((preview.counts[key] ?? 0) * 100) / total) }));
}

export function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

export function downloadPortable(file: PortableQualityProfile): void {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(file, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${file.name.replace(/[^\w.-]+/g, "-").replace(/^-+|-+$/g, "") || "quality-profile"}.sonara-quality.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// --- the `quality` settings group -----------------------------------------------------------------------------------

export interface QualitySettings {
  probe_on_import: boolean;
  analysis_scan_enabled: boolean;
  verification_scan_enabled: boolean;
  analyze_non_primary: boolean;
  window_start: string | null;
  window_end: string | null;
  timezone: string;
  max_concurrency: number;
  max_minutes_per_run: number;
  max_files_per_run: number;
  max_temp_gb: number;
  low_priority: boolean;
  verification: { acquisition: IntegrityLevel; upgrade_candidate: IntegrityLevel; library_scan: IntegrityLevel; restore: IntegrityLevel };
  spectrogram_cache_mb: number;
  monitoring_enabled: boolean;
  searches_per_run: number;
  searches_per_day: number;
  search_backoff_hours: number;
  max_backoff_days: number;
  max_search_attempts: number;
  auto_upgrade_enabled: boolean;
  inbox_candidates_to_review: boolean;
  replacement_default: Replacement;
  replace_without_backup_allowed: boolean;
  backup_maintenance_enabled: boolean;
  backup_retention: string;
  backup_retention_days: number;
  backup_keep_versions: number;
  backup_protection: "protected" | "standard";
  backup_quota_gb: number;
  backup_verify_interval_days: number;
  backup_expiring_notice_days: number;
  automatic_cleanup: boolean;
  cleanup_confirm_over: number;
  alternate_asset_fallback: boolean;
  digest_frequency: "off" | "daily" | "weekly";
  notification_min_severity: "info" | "warning" | "error";
  history_days: number;
}

export const qualitySettingsApi = {
  get: () => api.get<QualitySettings>("/settings/quality"),
  put: (settings: QualitySettings) => api.put<QualitySettings>("/settings/quality", settings),
};

export const qualitySettingsKey = [...qualityKeys.all, "settings"] as const;

export type SettingKind = "bool" | "number" | "time" | "text" | "select";

export interface SettingField {
  key: keyof QualitySettings;
  label: string;
  description: string;
  kind: SettingKind;
  /** It lets Sonara act on its own or remove something: the page says so, and turning it on asks first. */
  destructive?: string;
  min?: number;
  max?: number;
  unit?: string;
  options?: readonly { value: string; label: string }[];
}

export interface SettingGroup {
  title: string;
  description: string;
  fields: SettingField[];
}

const RETENTION_OPTIONS = [
  { value: "7d", label: "7 days" },
  { value: "30d", label: "30 days" },
  { value: "90d", label: "90 days" },
  { value: "1y", label: "1 year" },
  { value: "indefinite", label: "Keep indefinitely" },
  { value: "keep_latest", label: "Keep the latest only" },
  { value: "keep_versions", label: "Keep a number of versions" },
  { value: "preserve_originals", label: "Preserve originals" },
  { value: "custom", label: "A number of days" },
] as const;

export const INTEGRITY_LEVEL_LABELS: Record<IntegrityLevel, string> = {
  metadata: "Metadata only",
  container: "Container structure",
  partial_decode: "Partial decode",
  full_decode: "Full decode",
  checksum: "Checksum",
  comprehensive: "Comprehensive",
};

/** Every key of the settings group, grouped as the page shows them (the verification depths are edited apart). */
export const QUALITY_SETTING_GROUPS: readonly SettingGroup[] = [
  {
    title: "Analysis and verification",
    description: "Reading files never changes them. Scans of the whole library run only inside the window below.",
    fields: [
      { key: "probe_on_import", label: "Probe new files", description: "Read the header of each imported file (fast; no decoding).", kind: "bool" },
      { key: "analysis_scan_enabled", label: "Analyse the library on a schedule", description: "Measure encodings, loudness and signs of a lossy source across the library, inside the window.", kind: "bool" },
      { key: "verification_scan_enabled", label: "Verify the library on a schedule", description: "Check files for damage across the library, inside the window. An outage is never reported as corruption.", kind: "bool" },
      { key: "analyze_non_primary", label: "Analyse other copies too", description: "After the files that play, analyse a recording’s other present files.", kind: "bool" },
      { key: "spectrogram_cache_mb", label: "Spectrogram cache", description: "Room for rendered spectrograms.", kind: "number", min: 16, max: 100_000, unit: "MB" },
    ],
  },
  {
    title: "When background work runs",
    description: "Scheduled library scans (analysis and verification) start only inside this window and stop at its end. Upgrade searches don’t wait for it: their limits are under Upgrades.",
    fields: [
      { key: "window_start", label: "Window start", description: "HH:MM. Leave both empty to let scheduled scans run at any time.", kind: "time" },
      { key: "window_end", label: "Window end", description: "HH:MM; may be after midnight.", kind: "time" },
      { key: "timezone", label: "Time zone", description: "The window’s time zone (an IANA name such as Europe/Berlin).", kind: "text" },
      { key: "max_concurrency", label: "Files at once", description: "How many files a scan analyses or verifies at the same time.", kind: "number", min: 1, max: 8 },
      { key: "max_minutes_per_run", label: "Minutes per run", description: "A scheduled scan stops after this long (or at the end of the window, if that comes first).", kind: "number", min: 5, max: 1440, unit: "min" },
      { key: "max_files_per_run", label: "Files per run", description: "A scheduled scan takes at most this many files.", kind: "number", min: 1, max: 100_000 },
      { key: "max_temp_gb", label: "Temporary space", description: "The most temporary disk space a scan may use.", kind: "number", min: 1, max: 1000, unit: "GB" },
      { key: "low_priority", label: "Low CPU priority", description: "Analysis and verification decode at a low CPU priority, scheduled or not.", kind: "bool" },
    ],
  },
  {
    title: "Upgrades",
    description: "Monitoring looks for better versions; nothing is downloaded without the acquisition permissions, and nothing replaces a file without the profile’s replacement strategy.",
    fields: [
      { key: "monitoring_enabled", label: "Monitor for upgrades", description: "Search for better versions of watched recordings, within the limits below.", kind: "bool", destructive: "Sonara will search configured sources on its own, within the daily limits." },
      { key: "searches_per_run", label: "Searches per run", description: "", kind: "number", min: 1, max: 1000 },
      { key: "searches_per_day", label: "Searches per day", description: "0 stops searching.", kind: "number", min: 0, max: 100_000 },
      { key: "search_backoff_hours", label: "Wait after an empty search", description: "The first wait; it doubles after each empty search.", kind: "number", min: 1, max: 720, unit: "h" },
      { key: "max_backoff_days", label: "Longest wait", description: "", kind: "number", min: 1, max: 365, unit: "days" },
      { key: "max_search_attempts", label: "Searches per recording", description: "A recording is searched at most this many times, unless its quality profile sets its own number.", kind: "number", min: 1, max: 1000 },
      { key: "auto_upgrade_enabled", label: "Upgrade automatically", description: "Only for recordings set to “Allow automatic upgrades”: an eligible upgrade of the same recording that needs no approval is downloaded, verified and swapped in without asking, within the automatic-download limits.", kind: "bool", destructive: "Sonara will replace audio files on its own for recordings set to automatic upgrades (keeping a backup unless a profile says otherwise)." },
      { key: "inbox_candidates_to_review", label: "Hold Inbox quality variants for review", description: "When the Inbox quarantines a file as another quality of a recording you have, it’s offered as an upgrade. On: it waits in Quality’s review queue for a person and is never used automatically. The Inbox’s own decision doesn’t change: the file stays in quarantine either way.", kind: "bool" },
      {
        key: "replacement_default",
        label: "Default replacement",
        description: "What happens to the old file when a profile doesn’t choose.",
        kind: "select",
        options: REPLACEMENTS.map((value) => ({ value, label: REPLACEMENT_LABELS[value] })),
      },
      { key: "replace_without_backup_allowed", label: "Allow replacing without a backup", description: "Profiles may then delete the old file once the new one is verified. It can’t be undone.", kind: "bool", destructive: "Profiles that ask for it will delete replaced audio with no backup. A replaced file can’t be restored." },
      { key: "alternate_asset_fallback", label: "Play another copy when the preferred one is unreachable", description: "Never in the “original only” playback mode.", kind: "bool" },
    ],
  },
  {
    title: "Backups of replaced audio",
    description: "Kept where Sonara Storage routes audio backups. Profiles may override these defaults.",
    fields: [
      { key: "backup_maintenance_enabled", label: "Verify and expire backups on a schedule", description: "Checks backups and applies retention.", kind: "bool", destructive: "Backups past their retention will expire on schedule." },
      { key: "backup_retention", label: "Retention", description: "", kind: "select", options: RETENTION_OPTIONS },
      { key: "backup_retention_days", label: "Days (for “a number of days”)", description: "", kind: "number", min: 1, max: 36_500, unit: "days" },
      { key: "backup_keep_versions", label: "Versions (for “a number of versions”)", description: "", kind: "number", min: 1, max: 100 },
      {
        key: "backup_protection",
        label: "Protection",
        description: "Within their retention, protected backups are kept by cleanups and by Storage, and only an administrator can delete one (enforced by Sonara, not a provider’s object lock).",
        kind: "select",
        options: [
          { value: "protected", label: "Protected" },
          { value: "standard", label: "Standard" },
        ],
      },
      { key: "backup_quota_gb", label: "Backup quota", description: "0: no separate quota.", kind: "number", min: 0, max: 1_000_000, unit: "GB" },
      { key: "backup_verify_interval_days", label: "Verify every", description: "", kind: "number", min: 1, max: 3650, unit: "days" },
      { key: "backup_expiring_notice_days", label: "Announce expiry", description: "Days ahead.", kind: "number", min: 0, max: 365, unit: "days" },
      { key: "automatic_cleanup", label: "Delete expired backups automatically", description: "With scheduled maintenance on, each daily pass deletes up to “Confirm cleanups larger than” expired backups without a preview (the same checks as a cleanup; managers are told about the rest).", kind: "bool", destructive: "Expired backups will be deleted without asking. Deleted backups can’t be restored." },
      { key: "cleanup_confirm_over", label: "Confirm cleanups larger than", description: "Previews removing more backups need an administrator’s confirmation.", kind: "number", min: 1, max: 100_000, unit: "backups" },
    ],
  },
  {
    title: "Notifications and history",
    description: "",
    fields: [
      {
        key: "digest_frequency",
        label: "Quality digest",
        description: "The default for people who didn’t choose.",
        kind: "select",
        options: [
          { value: "off", label: "Off" },
          { value: "daily", label: "Daily" },
          { value: "weekly", label: "Weekly" },
        ],
      },
      {
        key: "notification_min_severity",
        label: "Notify from",
        description: "The default threshold.",
        kind: "select",
        options: [
          { value: "info", label: "Information" },
          { value: "warning", label: "Warnings" },
          { value: "error", label: "Errors" },
        ],
      },
      { key: "history_days", label: "Keep history for", description: "0 keeps it forever; otherwise at least 30 days. Older entries are deleted.", kind: "number", min: 0, max: 36_500, unit: "days" },
    ],
  },
];

export const VERIFICATION_TRIGGERS = [
  { key: "acquisition", label: "New downloads", description: "Every acquisition (keep it light: imports stay fast)." },
  { key: "upgrade_candidate", label: "Upgrade candidates", description: "Before a file may replace anything." },
  { key: "library_scan", label: "Library scans", description: "Scheduled scans (opt-in)." },
  { key: "restore", label: "Restores", description: "Before a restored file is used again." },
] as const;

/** Problems the server would refuse in the settings group (it checks the same). */
export function qualitySettingsProblems(s: QualitySettings): Record<string, string> {
  const problems: Record<string, string> = {};
  const clock = /^([01]\d|2[0-3]):[0-5]\d$/;
  for (const key of ["window_start", "window_end"] as const) {
    const value = s[key];
    if (value !== null && value !== "" && !clock.test(value)) problems[key] = "A time like 22:00.";
  }
  if (!s.window_start !== !s.window_end) problems.window_end = "Set both the start and the end, or neither.";
  else if (s.window_start && s.window_start === s.window_end) problems.window_end = "The window can’t start and end at the same time.";
  if (s.replacement_default === "replace_without_backup" && !s.replace_without_backup_allowed) problems.replacement_default = "Allow replacing without a backup first.";
  if (s.history_days !== 0 && s.history_days < 30) problems.history_days = "0 (forever) or at least 30 days.";
  for (const group of QUALITY_SETTING_GROUPS) {
    for (const field of group.fields) {
      if (field.kind !== "number") continue;
      const value = s[field.key] as number;
      if (typeof value !== "number" || Number.isNaN(value) || !Number.isInteger(value)) problems[field.key] = "Enter a whole number.";
      else if ((field.min !== undefined && value < field.min) || (field.max !== undefined && value > field.max)) problems[field.key] = `From ${field.min} to ${field.max}.`;
    }
  }
  return problems;
}

/** The destructive settings this change turns on (each needs a confirmation). */
export function newlyDestructive(before: QualitySettings, after: QualitySettings): SettingField[] {
  return QUALITY_SETTING_GROUPS.flatMap((g) => g.fields).filter((f) => f.destructive && f.kind === "bool" && !before[f.key] && after[f.key]);
}
