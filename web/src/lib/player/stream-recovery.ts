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
 * - Everything else (local files, decode errors) keeps the existing error.
 *
 * Pure decisions here; the audio engine does the work.
 */
import type { StreamDelivery } from "@/lib/api/types";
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
 * Whether to ask the server why a stream failed. Only when it reports availability (it has remote storage) or the
 * stream was already proxied: servers that store everything locally keep exactly the old behaviour.
 */
export function shouldInvestigate(track: { availability?: Availability }, src: string | null | undefined): boolean {
  return track.availability !== undefined || isProxied(src);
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
}

export type Recovery =
  | { kind: "proxy" }
  | { kind: "reload" }
  | { kind: "skip"; reason: "unavailable" | "archived" }
  | { kind: "fail" };

export function decideRecovery(f: FailureFacts): Recovery {
  if (f.availability === "unavailable" || f.availability === "archived") return { kind: "skip", reason: f.availability };
  if (f.attempts >= MAX_RECOVERIES) return { kind: "fail" };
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
