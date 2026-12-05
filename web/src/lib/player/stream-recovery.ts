/**
 * Phase 31: what the player does when a stream fails on a server with remote storage (contract §11).
 *
 * - A direct stream (the API answered with a redirect to a short-lived storage URL) that fails before playing —
 *   blocked by the page's CSP, or by the bucket's CORS — is retried once through Sonara with `proxy=1`.
 * - A direct stream that fails after it started (its URL expired) asks the API again, which signs a fresh URL, and
 *   carries on from the same position; if that fails too, it falls back to `proxy=1`.
 * - A stream through a cloud gateway (Phase 34) is handled like a direct one: its playback token expires or its
 *   budget runs out like a signed URL, and the API makes a new one (deciding again against the allowances).
 * - A proxied stream that drops mid-way is reconnected once.
 * - A track that can't be read at all (503 `media_unavailable`, or archived) is skipped with a toast.
 * - Phase 34: a stream the server refused (an allowance used up, a stream limit, a protective action, suspended cloud
 *   playback) is never retried: the player says why, then skips to the next track when another one may still play
 *   (music stored on the server), or stops.
 * - Phase 36: when every copy of the track's preferred file can't be reached (a storage outage) and the server now
 *   streams another version of the recording, the same stream URL is loaded again and carries on from the same
 *   position. Servers that can do that name the file they send in /stream-info (`audio_file_id`).
 * - Everything else (local files, decode errors) keeps the existing error.
 *
 * Pure decisions here; the audio engine does the work.
 */
import type { StreamDelivery, StreamInfo } from "@/lib/api/types";
import type { Availability } from "@/lib/storage/types";

export const PROXY_PARAM = "proxy";
/** Recoveries per queue entry before giving up with the usual error. */
export const MAX_RECOVERIES = 2;

/** The stream URL with `proxy=1`, keeping its other parameters. */
export function withProxy(url: string): string {
  const [path, query = ""] = url.split("?");
  const search = new URLSearchParams(query);
  search.set(PROXY_PARAM, "1");
  return `${path}?${search.toString()}`;
}

export function isProxied(url: string | null | undefined): boolean {
  if (!url) return false;
  const query = url.split("?")[1];
  return query ? new URLSearchParams(query).get(PROXY_PARAM) === "1" : false;
}

const STREAM_PATH = /\/tracks\/([0-9a-f-]{36})\/stream(?:\?|$)/i;

/** The track id in a stream URL (a part of a compilation streams its source track), or null. */
export function streamTrackId(url: string): string | null {
  return STREAM_PATH.exec(url)?.[1] ?? null;
}

/**
 * Whether to ask the server why a stream failed. Only when it reports availability (it has remote storage), the
 * stream was already proxied, or the server enforces playback limits (Phase 34; learnt from /stream-info): servers
 * that store everything locally and limit nothing keep exactly the old behaviour.
 */
export function shouldInvestigate(track: { availability?: Availability }, src: string | null | undefined, enforcing = streamLimits().enforcing, alternates = serverPlaysAlternates()): boolean {
  return track.availability !== undefined || isProxied(src) || enforcing || alternates;
}

// --- Phase 34: playback limits ------------------------------------------------------------------------------------

/** Error codes of streams the server refused on purpose (never worth retrying). */
export type DenialCode =
  | "quota_exhausted"
  | "approval_required"
  | "playback_restricted"
  | "cloud_playback_suspended"
  | "prefetch_disabled"
  | "offline_disabled"
  | "video_restricted"
  | "quota_unavailable"
  | "stream_limit"
  | "rate_limited";

const DENIAL_CODES = new Set<string>([
  "quota_exhausted",
  "approval_required",
  "playback_restricted",
  "cloud_playback_suspended",
  "prefetch_disabled",
  "offline_disabled",
  "video_restricted",
  "quota_unavailable",
  "stream_limit",
  "rate_limited",
]);

/** Refusals another track may get past (it can be stored on the server, or not be a video): skip to it. */
const SKIPPABLE = new Set<DenialCode>(["quota_exhausted", "approval_required", "cloud_playback_suspended", "video_restricted", "prefetch_disabled", "offline_disabled"]);

export interface Denial {
  code: DenialCode;
  /** The server's message: what ran out and when it resets, or what to do. */
  message: string;
}

/** A refusal from a failed /stream-info call, or null for any other error. */
export function denialFromError(error: { code?: string; message?: string } | null | undefined): Denial | null {
  if (!error?.code || !DENIAL_CODES.has(error.code)) return null;
  return { code: error.code as DenialCode, message: error.message || "This can’t be streamed right now." };
}

const DENIAL_TITLES: Record<DenialCode, string> = {
  quota_exhausted: "Streaming allowance used up",
  approval_required: "Streaming allowance used up",
  playback_restricted: "Streaming is paused for your account",
  cloud_playback_suspended: "Cloud playback is suspended",
  prefetch_disabled: "Prefetching is off",
  offline_disabled: "Offline downloads are off",
  video_restricted: "Music videos are off",
  quota_unavailable: "Playback limits can’t be checked",
  stream_limit: "Too many devices streaming",
  rate_limited: "Too many requests",
};

/** The toast for a refused track: the server's own explanation, and what the player did. */
export function denialToast(title: string, denial: Denial, skipped: boolean): { message: string; description: string } {
  const then = skipped ? "Skipped to the next track." : "Playback stopped.";
  return { message: `${DENIAL_TITLES[denial.code]}: “${title}”`, description: `${denial.message} ${then}` };
}

/** What the player last learnt about playback limits from /stream-info (module state: the engine and the quality
 * badge share it). `enforcing` is true once the server reported limits. */
interface StreamLimits {
  enforcing: boolean;
  prefetchAllowed: boolean;
  qualityHint: StreamInfo["quality_hint"] | null;
}

let limits: StreamLimits = { enforcing: false, prefetchAllowed: true, qualityHint: null };
/** Phase 36: the server plays another version of a recording when its preferred one can't be reached. */
let alternates = false;

export function streamLimits(): StreamLimits {
  return limits;
}

/** Remembers the limits a /stream-info answer carries (servers that enforce nothing leave them out), and (Phase 36)
 * whether the server plays another version of a recording when the preferred one can't be reached. */
export function rememberStreamLimits(info: Pick<StreamInfo, "prefetch_allowed" | "quality_hint" | "audio_file_id"> | null | undefined): void {
  if (!info) return;
  alternates = info.audio_file_id !== undefined;
  if (info.prefetch_allowed === undefined) {
    limits = { enforcing: false, prefetchAllowed: true, qualityHint: null };
    return;
  }
  limits = { enforcing: true, prefetchAllowed: info.prefetch_allowed, qualityHint: info.quality_hint ?? null };
}

/** A /stream-info call the server refused (the allowance is already used up): it enforces limits, so a failing stream
 * is worth asking about. */
export function noteStreamInfoError(error: { code?: string; message?: string } | null | undefined): void {
  if (denialFromError(error)) limits = { ...limits, enforcing: true };
}

/** Clears what was learnt (sign-out, another server). */
export function forgetStreamLimits(): void {
  limits = { enforcing: false, prefetchAllowed: true, qualityHint: null };
  alternates = false;
}

// --- Phase 36: another version of the recording -------------------------------------------------------------------

/** Whether the server plays another asset of a recording when its preferred one can't be reached (learnt from
 * /stream-info, which names the asset it sends on such servers). */
export function serverPlaysAlternates(): boolean {
  return alternates;
}

/** Whether the player may load the next track ahead of time. */
export function preloadAllowed(): boolean {
  return limits.prefetchAllowed;
}

export interface FailureFacts {
  /** The failing source already had `proxy=1`. */
  proxied: boolean;
  /** The deck had played some of it (an error now is mid-stream, e.g. an expired URL). */
  started: boolean;
  /** Recoveries already made for this queue entry. */
  attempts: number;
  /** How the server delivers it now (from /stream-info), or null when that couldn't be learned. */
  delivery: StreamDelivery | null;
  /** Whether it can be read now (from /stream-info or the error), or null. */
  availability: Availability | null;
  /** Phase 34: the server refused the stream on purpose (from the /stream-info error), or null. */
  denial?: Denial | null;
  /** Phase 36: the preferred file can't be reached and the server now streams another version (from /stream-info). */
  fallback?: boolean;
}

export type Recovery =
  | { kind: "proxy" }
  | { kind: "reload" }
  | { kind: "skip"; reason: "unavailable" | "archived" }
  | { kind: "denied"; denial: Denial; skip: boolean }
  | { kind: "fail" };

export function decideRecovery(f: FailureFacts): Recovery {
  // A refusal is never retried (no reload, no proxy fallback): it would only be refused again.
  if (f.denial) return { kind: "denied", denial: f.denial, skip: SKIPPABLE.has(f.denial.code) };
  if (f.availability === "unavailable" || f.availability === "archived") return { kind: "skip", reason: f.availability };
  if (f.attempts >= MAX_RECOVERIES) return { kind: "fail" };
  // The same URL now gets another version of the recording (the server chooses at each request).
  if (f.fallback) return { kind: "reload" };
  if ((f.delivery === "direct" || f.delivery === "gateway") && !f.proxied) return f.started && f.attempts === 0 ? { kind: "reload" } : { kind: "proxy" };
  if ((f.delivery === "proxied" || f.proxied) && f.started && f.attempts === 0) return { kind: "reload" };
  return { kind: "fail" };
}

/** Reads availability from a failed /stream-info call: 503 `media_unavailable` (with `details.reason`) or 409 `media_archived`. */
export function availabilityFromError(error: { status?: number; code?: string; details?: Record<string, unknown> | null } | null | undefined): Availability | null {
  if (!error) return null;
  if (error.code === "media_archived") return "archived";
  if (error.code === "media_unavailable") {
    const reason = error.details?.reason;
    return reason === "archived" || reason === "missing" ? reason : "unavailable";
  }
  return null;
}
