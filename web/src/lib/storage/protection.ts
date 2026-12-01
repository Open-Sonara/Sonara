/**
 * Phase 34: transfer allowances and usage protection (`/api/v1/storage/allowances`, `/api/v1/storage/protection`):
 * the client, query keys, labels and the allowance form's draft and checks. Pure helpers are tested in
 * protection.test.ts.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";
import type { ProtectiveActionKind } from "./types";

export type AllowanceScope = "installation" | "role" | "user" | "device" | "provider" | "location" | "library" | "media_type";
export type TrafficClass = "interactive" | "offline" | "all";
export type AllowancePeriod = "day" | "week" | "month" | "billing";
export type ReducedQuality = "high" | "standard" | "data_saver";
export type ExhaustionAction =
  | "prefer_local"
  | "other_location"
  | "reduce_quality"
  | "force_proxy"
  | "emergency"
  | "require_approval"
  | "block_cloud"
  | "disable_prefetch"
  | "block_offline"
  | "restrict_video"
  | "pause_background";

export interface AllowanceCounter {
  allowance_id: UUID;
  name: string;
  scope: AllowanceScope;
  scope_id: UUID | null;
  subject: string;
  user: { id: UUID; username: string; display_name: string } | null;
  period: AllowancePeriod;
  period_start: string;
  resets_at: string;
  limit_bytes: number | null;
  granted_bytes: number;
  used_bytes: number;
  remaining_bytes: number | null;
  requests: number;
  request_limit: number | null;
  emergency_bytes: number | null;
  exhausted: boolean;
  /** False when Redis was unavailable and this is the last copy saved in the database. */
  live: boolean;
  approval_requested_at: ISODateTime | null;
}

export interface AllowanceIn {
  name: string;
  enabled: boolean;
  scope: AllowanceScope;
  scope_id: UUID | null;
  media_type: "audio" | "video" | null;
  per_user: boolean;
  traffic_class: TrafficClass;
  deliveries: "cloud" | "all";
  period: AllowancePeriod;
  transfer_bytes: number | null;
  emergency_bytes: number | null;
  requests_per_minute: number | null;
  requests_per_period: number | null;
  max_streams: number | null;
  max_rate_kbps: number | null;
  low_percent: number;
  reduced_quality: ReducedQuality;
  actions: ExhaustionAction[];
  notes: string | null;
}

export interface Allowance extends AllowanceIn {
  id: UUID;
  scope_label: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  usage: AllowanceCounter[];
  approvals_waiting: number;
}

export interface ProtectiveAction {
  id: UUID;
  user: { id: UUID; username: string; display_name: string } | null;
  action: ProtectiveActionKind;
  label: string;
  value: number | null;
  until: ISODateTime;
  reason: string;
  source: "detector" | "admin" | "flow" | "budget";
  details: Record<string, unknown>;
  created_at: ISODateTime;
  lifted_at: ISODateTime | null;
  active: boolean;
}

export interface LocationEnforcement {
  id: UUID;
  name: string;
  local: boolean;
  streaming_mode: string;
  paid_fallback: boolean;
  enforcement: "strict" | "estimated" | "mixed";
}

export interface ProtectionStatus {
  active: boolean;
  detection_enabled: boolean;
  cloud_suspended: boolean;
  budget_suspended: boolean;
  locations: LocationEnforcement[];
  active_streams: number;
  remote_streams: number;
  flagged: { user_id: UUID; windows: number }[];
  allowances: number;
  actions_in_force: number;
}

export interface ActiveStream {
  id: string;
  user_id: string | null;
  device_id: string | null;
  track_id: string | null;
  network: string | null;
  delivery: string | null;
  location_id: string | null;
  started_at: number | null;
  expires_at: number;
}

interface Items<T> {
  items: T[];
}

const base = "/storage";
const enc = encodeURIComponent;

export const protectionApi = {
  allowances: () => api.get<Items<Allowance>>(`${base}/allowances`),
  createAllowance: (body: AllowanceIn) => api.post<Allowance>(`${base}/allowances`, body),
  updateAllowance: (id: UUID, body: Partial<AllowanceIn>) => api.patch<Allowance>(`${base}/allowances/${enc(id)}`, body),
  deleteAllowance: (id: UUID) => api.delete<void>(`${base}/allowances/${enc(id)}`),
  usage: (id: UUID) => api.get<Items<AllowanceCounter>>(`${base}/allowances/${enc(id)}/usage`),
  grant: (id: UUID, body: { subject: string; bytes: number }) => api.post<AllowanceCounter>(`${base}/allowances/${enc(id)}/grant`, body),
  status: () => api.get<ProtectionStatus>(`${base}/protection`),
  actions: (includeEnded = false) => api.get<Items<ProtectiveAction>>(`${base}/protection/actions`, { query: { include_ended: includeEnded || undefined } }),
  takeAction: (body: { user_id: UUID | null; action: ProtectiveActionKind; minutes: number; reason: string; value?: number | null }) =>
    api.post<ProtectiveAction>(`${base}/protection/actions`, body),
  liftAction: (id: UUID) => api.post<ProtectiveAction>(`${base}/protection/actions/${enc(id)}/lift`),
  extendAction: (id: UUID, minutes: number) => api.post<ProtectiveAction>(`${base}/protection/actions/${enc(id)}/extend`, { minutes }),
  streams: () => api.get<{ active: number; remote: number; items: ActiveStream[] }>(`${base}/protection/streams`),
};

export const protectionKeys = {
  allowances: ["storage", "allowances"] as const,
  status: ["storage", "protection"] as const,
  actions: (includeEnded: boolean) => ["storage", "protection", "actions", includeEnded] as const,
  streams: ["storage", "protection", "streams"] as const,
};

// --- labels -----------------------------------------------------------------------------------------------------

export const SCOPE_LABELS: Record<AllowanceScope, string> = {
  installation: "Everyone",
  role: "A role",
  user: "One person",
  device: "One device",
  provider: "A storage provider",
  location: "A storage location",
  library: "A library",
  media_type: "A kind of media",
};

export const SCOPE_NEEDS_TARGET: Record<AllowanceScope, boolean> = {
  installation: false,
  role: true,
  user: true,
  device: true,
  provider: true,
  location: true,
  library: true,
  media_type: false,
};

/** Scopes where each person can get their own counter instead of one shared pool. */
export const SHARED_SCOPES: AllowanceScope[] = ["installation", "role", "provider", "location", "library", "media_type"];

export const CLASS_LABELS: Record<TrafficClass, { title: string; description: string }> = {
  interactive: { title: "Playback", description: "Streams and next-track prefetching." },
  offline: { title: "Offline downloads", description: "Downloads for offline listening and sync." },
  all: { title: "Both", description: "Playback and offline downloads together." },
};

export const PERIOD_LABELS: Record<AllowancePeriod, string> = {
  day: "Per day",
  week: "Per week (Monday to Sunday)",
  month: "Per calendar month",
  billing: "Per billing period",
};

export const PERIOD_WORDS: Record<AllowancePeriod, string> = { day: "today", week: "this week", month: "this month", billing: "this billing period" };

export const QUALITY_LABELS: Record<ReducedQuality, string> = { high: "High", standard: "Standard", data_saver: "Data saver" };

export const ACTION_LABELS: Record<ExhaustionAction, { title: string; description: string; kind: "source" | "low" | "restriction" | "stop" }> = {
  prefer_local: { title: "Play a copy on this server", description: "Music stored on this server or in its cache keeps playing.", kind: "source" },
  other_location: {
    title: "Use a paid fallback location",
    description: "Another location marked “may serve as a paid fallback” plays instead. Without that mark Sonara never switches to another paid provider.",
    kind: "source",
  },
  reduce_quality: { title: "Lower the quality while some is left", description: "Below the warning level, streams use the reduced quality.", kind: "low" },
  force_proxy: {
    title: "Stream through Sonara while some is left",
    description: "Below the warning level, direct links stop and streams go through this server, so the end of the allowance is enforced exactly.",
    kind: "low",
  },
  emergency: { title: "Use the emergency allowance", description: "Keep playing from the emergency bytes; administrators are told.", kind: "source" },
  require_approval: { title: "Ask an administrator", description: "Refuse and notify administrators, who can grant more for this period.", kind: "stop" },
  block_cloud: { title: "Stop cloud streaming", description: "Refuse cloud streams; actions after this one are ignored.", kind: "stop" },
  disable_prefetch: { title: "Turn off prefetching", description: "Players stop loading the next track ahead.", kind: "restriction" },
  block_offline: { title: "Turn off offline downloads", description: "Downloads for offline listening are refused.", kind: "restriction" },
  restrict_video: { title: "Turn off music videos", description: "Music videos are refused.", kind: "restriction" },
  pause_background: { title: "Pause background work", description: "Replication and other background transfers on the covered locations wait for the next period.", kind: "restriction" },
};

export const ALL_ACTIONS = Object.keys(ACTION_LABELS) as ExhaustionAction[];

export const PROTECTIVE_LABELS: Record<ProtectiveActionKind, { title: string; description: string }> = {
  notify: { title: "Notify administrators", description: "Only a notification." },
  reduce_concurrency: { title: "Reduce simultaneous streams", description: "At most the reduced number of devices stream at once." },
  disable_prefetch: { title: "Turn off prefetching", description: "No speculative transfers." },
  suspend_cloud: { title: "Suspend cloud playback", description: "Cloud copies don’t play; music on this server and in its cache still does." },
  require_reauth: { title: "Require signing in again", description: "Every sign-in of the account ends now." },
  force_proxy: { title: "Stream through Sonara", description: "No direct links; streams are counted exactly." },
  restrict_account: { title: "Restrict streaming", description: "The account can’t stream until the action ends." },
};

export const ENFORCEMENT_TEXT: Record<LocationEnforcement["enforcement"], { label: string; description: string }> = {
  strict: { label: "Strict", description: "Streams go through Sonara: every byte is counted and allowances stop exactly at their limit." },
  estimated: {
    label: "Estimated",
    description:
      "Direct streaming: Sonara counts the size of what it links to. A signed link works for anyone who has it until it expires; it can’t be made single-use or revoked early.",
  },
  mixed: { label: "Estimated or strict", description: "Direct when the player can play the file, otherwise through Sonara." },
};

// --- the allowance form -------------------------------------------------------------------------------------------

export type ByteUnit = "MB" | "GB" | "TB";
const UNIT: Record<ByteUnit, number> = { MB: 1024 ** 2, GB: 1024 ** 3, TB: 1024 ** 4 };

/** A byte count as an amount in the largest unit that keeps it a round number (for editing). */
export function splitBytes(bytes: number | null): { amount: number | null; unit: ByteUnit } {
  if (bytes == null) return { amount: null, unit: "GB" };
  for (const unit of ["TB", "GB", "MB"] as ByteUnit[]) {
    const hundredths = (bytes / UNIT[unit]) * 100;
    if (hundredths >= 100 && Math.abs(hundredths - Math.round(hundredths)) < 1e-6) return { amount: Math.round(hundredths) / 100, unit };
  }
  return { amount: Math.round((bytes / UNIT.MB) * 100) / 100, unit: "MB" };
}

export function joinBytes(amount: number | null, unit: ByteUnit): number | null {
  if (amount == null || Number.isNaN(amount) || amount <= 0) return null;
  return Math.round(amount * UNIT[unit]);
}

export interface AllowanceDraft {
  name: string;
  enabled: boolean;
  scope: AllowanceScope;
  scopeId: string;
  mediaType: "audio" | "video";
  perUser: boolean;
  trafficClass: TrafficClass;
  countLocal: boolean;
  period: AllowancePeriod;
  transferAmount: number | null;
  transferUnit: ByteUnit;
  emergencyAmount: number | null;
  emergencyUnit: ByteUnit;
  requestsPerMinute: number | null;
  requestsPerPeriod: number | null;
  maxStreams: number | null;
  maxRateKbps: number | null;
  lowPercent: number;
  reducedQuality: ReducedQuality;
  actions: ExhaustionAction[];
  notes: string;
}

export const DEFAULT_ACTIONS: ExhaustionAction[] = ["prefer_local", "disable_prefetch"];

export function emptyDraft(): AllowanceDraft {
  return {
    name: "",
    enabled: true,
    scope: "installation",
    scopeId: "",
    mediaType: "audio",
    perUser: true,
    trafficClass: "interactive",
    countLocal: false,
    period: "month",
    transferAmount: null,
    transferUnit: "GB",
    emergencyAmount: null,
    emergencyUnit: "GB",
    requestsPerMinute: null,
    requestsPerPeriod: null,
    maxStreams: null,
    maxRateKbps: null,
    lowPercent: 20,
    reducedQuality: "data_saver",
    actions: [...DEFAULT_ACTIONS],
    notes: "",
  };
}

export function draftFrom(a: Allowance): AllowanceDraft {
  const transfer = splitBytes(a.transfer_bytes);
  const emergency = splitBytes(a.emergency_bytes);
  return {
    name: a.name,
    enabled: a.enabled,
    scope: a.scope,
    scopeId: a.scope_id ?? "",
    mediaType: a.media_type ?? "audio",
    perUser: a.per_user,
    trafficClass: a.traffic_class,
    countLocal: a.deliveries === "all",
    period: a.period,
    transferAmount: transfer.amount,
    transferUnit: transfer.unit,
    emergencyAmount: emergency.amount,
    emergencyUnit: emergency.unit,
    requestsPerMinute: a.requests_per_minute,
    requestsPerPeriod: a.requests_per_period,
    maxStreams: a.max_streams,
    maxRateKbps: a.max_rate_kbps,
    lowPercent: a.low_percent,
    reducedQuality: a.reduced_quality,
    actions: [...a.actions],
    notes: a.notes ?? "",
  };
}

const optional = (n: number | null): number | null => (n == null || Number.isNaN(n) || n <= 0 ? null : Math.round(n));

export function draftToBody(d: AllowanceDraft): AllowanceIn {
  return {
    name: d.name.trim(),
    enabled: d.enabled,
    scope: d.scope,
    scope_id: SCOPE_NEEDS_TARGET[d.scope] ? d.scopeId || null : null,
    media_type: d.scope === "media_type" ? d.mediaType : null,
    per_user: SHARED_SCOPES.includes(d.scope) ? d.perUser : false,
    traffic_class: d.trafficClass,
    deliveries: d.countLocal ? "all" : "cloud",
    period: d.period,
    transfer_bytes: joinBytes(d.transferAmount, d.transferUnit),
    emergency_bytes: joinBytes(d.emergencyAmount, d.emergencyUnit),
    requests_per_minute: optional(d.requestsPerMinute),
    requests_per_period: optional(d.requestsPerPeriod),
    max_streams: optional(d.maxStreams),
    max_rate_kbps: optional(d.maxRateKbps),
    low_percent: Math.round(d.lowPercent),
    reduced_quality: d.reducedQuality,
    actions: d.actions,
    notes: d.notes.trim() || null,
  };
}

export function validateDraft(d: AllowanceDraft): FieldErrors {
  const errors: FieldErrors = {};
  const body = draftToBody(d);
  if (!body.name) errors.name = "Give the allowance a name.";
  if (SCOPE_NEEDS_TARGET[d.scope] && !d.scopeId) errors.scopeId = "Choose what this allowance covers.";
  if (!body.transfer_bytes && !body.requests_per_minute && !body.requests_per_period && !body.max_streams && !body.max_rate_kbps)
    errors.limits = "Set at least one limit.";
  if (body.max_rate_kbps != null && body.max_rate_kbps < 64) errors.maxRateKbps = "At least 64 kbps.";
  if (Number.isNaN(d.lowPercent) || d.lowPercent < 0 || d.lowPercent > 99) errors.lowPercent = "Between 0 and 99 %.";
  if (d.actions.includes("emergency") && !(body.emergency_bytes && body.transfer_bytes))
    errors.emergency = "The emergency action needs a transfer limit and an emergency allowance.";
  if (body.emergency_bytes && !body.transfer_bytes) errors.emergency = "An emergency allowance needs a transfer limit.";
  return errors;
}

/** Moves one action up (-1) or down (+1) in the ordered list. */
export function moveAction(actions: ExhaustionAction[], index: number, by: -1 | 1): ExhaustionAction[] {
  const target = index + by;
  if (target < 0 || target >= actions.length) return actions;
  const next = [...actions];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** What happens, in order, when an allowance runs out: the lines the editor and the list show. */
export function describeActions(actions: ExhaustionAction[]): string[] {
  const out: string[] = [];
  for (const action of actions) {
    out.push(ACTION_LABELS[action].title);
    if (action === "block_cloud" || action === "require_approval") return out;
  }
  out.push("Refuse the stream");
  return out;
}

/** A counter's share used, 0–1 (null without a byte limit). */
export function usedShare(c: Pick<AllowanceCounter, "limit_bytes" | "granted_bytes" | "used_bytes">): number | null {
  if (c.limit_bytes == null) return null;
  const limit = c.limit_bytes + c.granted_bytes;
  return limit > 0 ? Math.min(1, c.used_bytes / limit) : 1;
}

/** The counter's subject as people read it. */
export function subjectLabel(c: Pick<AllowanceCounter, "subject" | "user">): string {
  if (c.subject === "*") return "Everyone together";
  if (c.user) return c.user.display_name || c.user.username;
  return "A deleted account";
}

/** The location warning above an hour of link lifetime (direct streaming only). */
export const LONG_LINK_SECONDS = 3600;

export function linkLifetimeWarning(seconds: number, streamingMode: string): string | null {
  if (streamingMode === "proxied" || Number.isNaN(seconds) || seconds <= LONG_LINK_SECONDS) return null;
  return "A signed link works for anyone who has it until it expires, and Sonara can’t revoke it early. Links valid for more than an hour can be shared and reused for that long; keep this short unless players lose links during long pauses.";
}
