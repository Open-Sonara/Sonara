/**
 * Sonara Quality (Phase 36), QC: collections, notifications, reports and Rewind (docs/API.md "Collections,
 * notifications, reports and Rewind"). Collections judge quality only through Sonara Quality: an owned recording stays
 * owned whatever its quality, and "Not applicable" means the collection has no quality profile. Nothing here guesses a
 * value the server didn't send. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { qualityKeys } from "./api";
import type { QualityJobAccepted } from "./types";

const enc = encodeURIComponent;

// --- collections ----------------------------------------------------------------------------------------------------

/** A requirement's quality (`collection_requirements.quality_state`), for owned recordings only. */
export const REQUIREMENT_QUALITY_STATES = ["preferred", "acceptable", "temporary", "below_quality", "not_assessable", "not_applicable"] as const;
export type RequirementQualityState = (typeof REQUIREMENT_QUALITY_STATES)[number];

export const REQUIREMENT_QUALITY_LABELS: Record<RequirementQualityState, string> = {
  preferred: "Preferred quality",
  acceptable: "Acceptable quality",
  temporary: "Temporary fallback",
  below_quality: "Below the quality wanted",
  not_assessable: "Quality unknown",
  not_applicable: "Not applicable",
};

/** The `quality` filter of `GET /collections/{id}/requirements` (§52.29). */
export const COLLECTION_QUALITY_FILTERS = ["preferred", "acceptable", "temporary", "below_minimum", "unknown", "upgrade_available", "unavailable", "review"] as const;
export type CollectionQualityFilter = (typeof COLLECTION_QUALITY_FILTERS)[number];

export const COLLECTION_QUALITY_FILTER_LABELS: Record<CollectionQualityFilter, string> = {
  preferred: "Preferred quality",
  acceptable: "Acceptable quality",
  temporary: "Temporary fallbacks",
  below_minimum: "Below the quality wanted",
  unknown: "Quality unknown",
  upgrade_available: "Upgrade available",
  unavailable: "Unavailable or damaged",
  review: "Waiting for review",
};

/** How many owned recordings are in each quality state (`stats.extra.quality`, `statistics.quality_coverage`). */
export interface QualityCoverage {
  applicable: number;
  preferred: number;
  acceptable: number;
  temporary: number;
  below_quality: number;
  not_assessable: number;
  not_applicable: number;
}

/** Where a collection's quality profile comes from (`stats.extra.quality_profile`, `statistics.quality_profile`). */
export interface CollectionQualityProfile {
  applicable: boolean;
  id: UUID | null;
  name: string | null;
  source: "assignment" | "profile" | "official" | "legacy" | null;
  legacy: Record<string, unknown> | null;
}

const COVERAGE_KEYS = ["applicable", "preferred", "acceptable", "temporary", "below_quality", "not_assessable", "not_applicable"] as const;

/** The coverage a collection's stored statistics carry, or null when they were counted before Phase 36. */
export function coverageOf(stats: { extra?: Record<string, unknown> | null } | null | undefined): QualityCoverage | null {
  const raw = stats?.extra?.quality;
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const out = {} as QualityCoverage;
  for (const key of COVERAGE_KEYS) out[key] = typeof value[key] === "number" ? (value[key] as number) : 0;
  return out;
}

/** The quality profile a collection's stored statistics name, or null when they were counted before Phase 36. */
export function profileOf(stats: { extra?: Record<string, unknown> | null } | null | undefined): CollectionQualityProfile | null {
  const raw = stats?.extra?.quality_profile;
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Partial<CollectionQualityProfile>;
  return { applicable: value.applicable === true, id: value.id ?? null, name: value.name ?? null, source: value.source ?? null, legacy: value.legacy ?? null };
}

const count = (n: number) => n.toLocaleString("en-US");

/** "12 of 40 at the preferred quality", or "Not applicable" (no profile), or "Not counted yet". */
export function coverageText(coverage: QualityCoverage | null, profile: CollectionQualityProfile | null): string {
  if (!coverage) return "Not counted yet";
  if ((profile && !profile.applicable) || coverage.applicable === 0) return profile && !profile.applicable ? "Not applicable" : "No owned recordings to judge";
  return `${count(coverage.preferred)} of ${count(coverage.applicable)} at the preferred quality`;
}

/** The states with recordings in them, in order, for a breakdown (never colour alone: each has its words). */
export function coverageParts(coverage: QualityCoverage | null): { state: RequirementQualityState; label: string; count: number }[] {
  if (!coverage) return [];
  return REQUIREMENT_QUALITY_STATES.filter((s) => coverage[s] > 0).map((s) => ({ state: s, label: REQUIREMENT_QUALITY_LABELS[s], count: coverage[s] }));
}

/** Where the profile comes from, in words. */
export function profileSourceText(profile: CollectionQualityProfile | null): string {
  if (!profile || !profile.applicable) return "No quality profile: quality isn’t judged for this collection.";
  switch (profile.source) {
    case "assignment":
      return `${profile.name ?? "A quality profile"}, assigned to this collection.`;
    case "profile":
      return `${profile.name ?? "A quality profile"}, from the collection’s monitoring profile.`;
    case "official":
      return `${profile.name ?? "An official quality profile"}, the official profile its monitoring profile uses.`;
    case "legacy":
      return "The monitoring profile’s own rules (lossless, lowest bitrate), until it names a quality profile.";
    default:
      return profile.name ?? "A quality profile";
  }
}

/** A requirement as the quality filter lists it (only what the list shows; docs/API.md "Requirement"). */
export interface QualityRequirementRow {
  id: UUID;
  title: string | null;
  artist_name: string | null;
  release_title: string | null;
  satisfaction: string;
  quality_state: RequirementQualityState | null;
  quality_label: string | null;
  upgrade_available: boolean;
  track: { id: UUID; title: string } | null;
  track_hidden: boolean;
}

export interface QualityRequirementPage {
  items: QualityRequirementRow[];
  next_cursor: string | null;
}

export interface UpgradeRequestInput {
  track_ids?: UUID[];
  states?: ("below_quality" | "temporary" | "acceptable")[];
  limit?: number;
}

export interface UpgradeRequestItem {
  track_id: UUID;
  ok: boolean;
  watch_id: UUID | null;
  request_only: boolean | null;
  reason: string | null;
  message?: string;
}

export interface UpgradeRequestResult {
  requested: number;
  items: UpgradeRequestItem[];
}

/** "Asked for better versions of 3 recordings (2 couldn't be asked for)". */
export function upgradeRequestText(result: UpgradeRequestResult): string {
  const failed = result.items.length - result.requested;
  if (result.items.length === 0) return "No owned recordings are below the quality wanted.";
  const asked = `Asked for better versions of ${count(result.requested)} recording${result.requested === 1 ? "" : "s"}`;
  return failed > 0 ? `${asked} (${count(failed)} couldn’t be asked for)` : asked;
}

// --- notifications --------------------------------------------------------------------------------------------------

export const QUALITY_SEVERITIES = ["info", "warning", "error"] as const;
export type QualitySeverity = (typeof QUALITY_SEVERITIES)[number];
export const SEVERITY_LABELS: Record<QualitySeverity, string> = {
  info: "Everything (information, warnings and errors)",
  warning: "Warnings and errors",
  error: "Errors only",
};

export const QUALITY_FREQUENCIES = ["instant", "daily", "weekly"] as const;
export type QualityFrequency = (typeof QUALITY_FREQUENCIES)[number];
export const FREQUENCY_LABELS: Record<QualityFrequency, string> = {
  instant: "As they happen",
  daily: "A daily digest",
  weekly: "A weekly digest",
};

export interface QualityNotificationEvent {
  event: string;
  severity: QualitySeverity;
  in_digest: boolean;
}

/** `GET /quality/notifications`. */
export interface QualityNotificationSettings {
  frequency: QualityFrequency;
  chosen_frequency: QualityFrequency | null;
  default_frequency: QualityFrequency;
  digests_available: boolean;
  min_severity: QualitySeverity;
  chosen_min_severity: QualitySeverity | null;
  default_min_severity: QualitySeverity;
  muted: boolean;
  events: QualityNotificationEvent[];
  last_digest_at: string | null;
}

export interface QualityNotificationsInput {
  frequency?: QualityFrequency | null;
  min_severity?: QualitySeverity | null;
}

// --- reports --------------------------------------------------------------------------------------------------------

export type QualityReportPeriod = "day" | "week" | "month";

/** `GET /quality/report`. */
export interface QualityReport {
  period: QualityReportPeriod;
  since: string;
  until: string;
  counts: Record<string, number>;
  text: string;
  compliance: Record<string, number>;
}

// --- Rewind ---------------------------------------------------------------------------------------------------------

export interface QualityInsightCard {
  type: string;
  [key: string]: unknown;
}

export interface QualityInsightPart {
  available: boolean;
  reason: string | null;
}

/** A Rewind report's `quality_insights`. */
export interface QualityInsights {
  cards: QualityInsightCard[];
  library: QualityInsightPart;
  listening: QualityInsightPart & { covered_plays: number; total_plays: number; since: string | null };
}

/** Quality insights a listener can turn off one by one (`preferences.rewind.hidden_cards`). `library`: about the shared
 * library (people with quality.use), not their listening. */
export const QUALITY_INSIGHTS: { type: string; label: string; description: string; library: boolean }[] = [
  { type: "quality_upgrades", label: "Quality upgrades", description: "Recordings the library replaced with a verified better version.", library: true },
  { type: "quality_formats", label: "Upgrade formats", description: "The formats those upgrades arrived in.", library: true },
  { type: "quality_restorations", label: "Restored versions", description: "Previous versions brought back from their backups.", library: true },
  { type: "quality_compliance", label: "Quality trend", description: "Recordings whose quality got better or worse against their profile.", library: true },
  { type: "quality_listening", label: "Listening quality", description: "How much of what you played was lossless, hi-res or converted for streaming.", library: false },
];

/** The quality insights a Rewind report carries, or null (older reports). */
export function qualityInsightsOf(report: object | null | undefined): QualityInsights | null {
  const raw = (report as { quality_insights?: unknown } | null | undefined)?.quality_insights;
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Partial<QualityInsights>;
  if (!Array.isArray(value.cards)) return null;
  return {
    cards: value.cards.filter((c): c is QualityInsightCard => !!c && typeof (c as QualityInsightCard).type === "string"),
    library: value.library ?? { available: false, reason: null },
    listening: value.listening ?? { available: false, reason: null, covered_plays: 0, total_plays: 0, since: null },
  };
}

const n = (value: unknown): number => (typeof value === "number" ? value : 0);
const plural = (value: number, word: string, many = `${word}s`) => `${count(value)} ${value === 1 ? word : many}`;
const percent = (value: unknown) => `${n(value).toLocaleString("en-US", { maximumFractionDigits: 1 })}%`;

/** One quality insight in words: a title, the main value and a detail line. Unknown types are left out (null). */
export function qualityInsightText(card: QualityInsightCard): { title: string; value: string; detail: string } | null {
  switch (card.type) {
    case "quality_upgrades": {
      const parts = [n(card.lossless) ? `${plural(n(card.lossless), "brought", "brought")} lossless` : "", n(card.fallbacks_replaced) ? `${plural(n(card.fallbacks_replaced), "replaced", "replaced")} a temporary fallback` : ""].filter(Boolean);
      return { title: "Verified quality upgrades", value: plural(n(card.count), "recording"), detail: parts.join(" · ") };
    }
    case "quality_formats": {
      const formats = Array.isArray(card.formats) ? (card.formats as { codec: string; count: number }[]) : [];
      if (formats.length === 0) return null;
      return { title: "Upgrades arrived as", value: formats[0].codec.toUpperCase(), detail: formats.map((f) => `${f.codec.toUpperCase()}: ${count(f.count)}`).join(" · ") };
    }
    case "quality_restorations":
      return { title: "Previous versions restored", value: plural(n(card.count), "recording"), detail: "From their verified backups" };
    case "quality_compliance":
      return { title: "Quality against the profiles", value: `${count(n(card.improved))} better`, detail: n(card.worsened) ? `${count(n(card.worsened))} worse` : "None got worse" };
    case "quality_listening":
      return {
        title: "Lossless listening",
        value: percent(card.lossless_share),
        detail: [`${percent(card.hires_share)} hi-res`, `${percent(card.transcoded_share)} converted`, n(card.fallback_plays) ? `${plural(n(card.fallback_plays), "play")} of a fallback` : ""].filter(Boolean).join(" · "),
      };
    default:
      return null;
  }
}

/** The line a share card may add when its owner chooses (never by default): their lossless listening. */
export function qualityShareLine(insights: QualityInsights | null): string | null {
  const listening = insights?.cards.find((c) => c.type === "quality_listening");
  if (listening && n(listening.plays) > 0) return `${percent(listening.lossless_share)} lossless listening`;
  return null;
}

// --- client ---------------------------------------------------------------------------------------------------------

export const qualityAutomationApi = {
  notifications: () => api.get<QualityNotificationSettings>("/quality/notifications"),
  updateNotifications: (body: QualityNotificationsInput) => api.put<QualityNotificationSettings>("/quality/notifications", body),
  report: (period: QualityReportPeriod) => api.get<QualityReport>(`/quality/report?period=${enc(period)}`),
  requestReport: (period: QualityReportPeriod, send: boolean) => api.post<QualityJobAccepted>("/quality/reports", { period, send }),
  /** A collection's eligible requirements whose owned recording matches a quality filter (`GET …/requirements?quality=`). */
  requirements: (collectionId: UUID, quality: CollectionQualityFilter, cursor?: string | null) =>
    api.get<QualityRequirementPage>(`/collections/${enc(collectionId)}/requirements?state=eligible&quality=${enc(quality)}&limit=50${cursor ? `&cursor=${enc(cursor)}` : ""}`),
  requestCollectionUpgrades: (collectionId: UUID, body: UpgradeRequestInput = {}) =>
    api.post<UpgradeRequestResult>(`/collections/${enc(collectionId)}/quality/upgrade-requests`, body),
};

export const qualityAutomationKeys = {
  notifications: [...qualityKeys.all, "notifications"] as const,
  report: (period: QualityReportPeriod) => [...qualityKeys.all, "report", period] as const,
  requirements: (collectionId: UUID, quality: CollectionQualityFilter) => [...qualityKeys.all, "collection-requirements", collectionId, quality] as const,
};
