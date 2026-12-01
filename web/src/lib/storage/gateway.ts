/**
 * The cloud gateway's settings on a location's Streaming tab (Phase 34): validation, the request body and the
 * Worker settings to copy. Pure functions, so the rules and the wording are tested.
 */
import type { FieldErrors } from "@/lib/utils/validation";
import type { ProbeResult } from "./location-display";
import type { GatewayIn, LocationGateway, StorageLocation } from "./types";

export const GATEWAY_SECRET_MIN = 32;
export const GATEWAY_SECRET_MAX = 512;
export const GATEWAY_MAX_STREAMS = 100;

export interface GatewayDraft {
  url: string;
  /** Empty keeps the current secret. */
  secret: string;
  /** null or NaN: no limit from this setting. */
  maxStreams: number | null;
}

export function gatewayDraft(gateway: LocationGateway | null | undefined): GatewayDraft {
  return { url: gateway?.url ?? "", secret: "", maxStreams: gateway?.max_streams_per_user ? gateway.max_streams_per_user : null };
}

/** The Worker's https address, without a trailing slash, or null when it isn't one. */
export function gatewayUrl(value: string): string | null {
  const text = value.trim();
  let parsed: URL;
  try {
    parsed = new URL(text);
  } catch {
    return null;
  }
  if (parsed.protocol !== "https:" || !parsed.hostname || parsed.username || parsed.password || parsed.search || parsed.hash) return null;
  return text.replace(/\/+$/, "");
}

export function validateGateway(draft: GatewayDraft, { hasSecret }: { hasSecret: boolean }): FieldErrors {
  const errors: FieldErrors = {};
  if (!draft.url.trim()) errors.url = "Enter the Worker’s address.";
  else if (gatewayUrl(draft.url) === null) errors.url = "Use the Worker’s https address, like https://media.example.com (no user name, query or #).";
  const secret = draft.secret.trim();
  if (!secret && !hasSecret) errors.secret = "Enter the secret you gave the Worker.";
  else if (secret && (secret.length < GATEWAY_SECRET_MIN || secret.length > GATEWAY_SECRET_MAX)) errors.secret = `Use ${GATEWAY_SECRET_MIN} to ${GATEWAY_SECRET_MAX} characters.`;
  else if (secret && /\s/.test(secret)) errors.secret = "Use a secret without spaces.";
  const max = draft.maxStreams;
  if (max !== null && !Number.isNaN(max) && (!Number.isInteger(max) || max < 0 || max > GATEWAY_MAX_STREAMS)) errors.maxStreams = `Use a whole number from 0 to ${GATEWAY_MAX_STREAMS}, or leave it empty.`;
  return errors;
}

/** The `gateway` part of `PATCH /storage/locations/{id}`. The secret is sent only when one was typed. */
export function buildGatewayBody(draft: GatewayDraft): GatewayIn {
  const body: GatewayIn = { url: gatewayUrl(draft.url) ?? draft.url.trim() };
  const secret = draft.secret.trim();
  if (secret) body.secret = secret;
  const max = draft.maxStreams;
  body.max_streams_per_user = max === null || Number.isNaN(max) ? 0 : max;
  return body;
}

export function gatewayDirty(draft: GatewayDraft, gateway: LocationGateway | null | undefined): boolean {
  const saved = gatewayDraft(gateway);
  const max = (v: number | null) => (v === null || Number.isNaN(v) ? 0 : v);
  return draft.secret.trim() !== "" || draft.url.trim().replace(/\/+$/, "") !== saved.url || max(draft.maxStreams) !== max(saved.maxStreams);
}

/** The wrangler.toml lines for this location (the secrets are set with `wrangler secret put`, never written here). */
export function workerSettings(location: Pick<StorageLocation, "id" | "bucket" | "prefix">, sonaraOrigin: string): string {
  const quote = (v: string) => JSON.stringify(v);
  return [
    "[[r2_buckets]]",
    'binding = "MEDIA"',
    `bucket_name = ${quote(location.bucket ?? "")}`,
    "",
    "[vars]",
    `SONARA_URL = ${quote(sonaraOrigin)}`,
    `SONARA_LOCATION_ID = ${quote(location.id)}`,
    `KEY_PREFIX = ${quote(location.prefix)}`,
    `ALLOWED_ORIGINS = ${quote(sonaraOrigin)}`,
  ].join("\n");
}

/** Whether the page is served over https (the Worker can only report back to an https address). */
export function sonaraOriginIssue(origin: string): string | null {
  return origin.startsWith("https://") ? null : "The Worker reports usage to Sonara over https. Open Sonara at its public https address (SONARA_PUBLIC_URL) and use that as SONARA_URL.";
}

/** The outcome of loading the test file through the gateway, once plainly and once with CORS (as the player does). */
export function gatewayCheckVerdict(plain: ProbeResult, cors: ProbeResult | null): { ok: boolean; text: string } {
  if (plain === "csp") return { ok: false, text: "The browser blocked the gateway’s address: this page was loaded before Sonara allowed it. Reload the page and check again." };
  if (plain === "timeout") return { ok: false, text: "The test file didn’t load through the gateway within 15 seconds." };
  if (plain === "error") {
    return {
      ok: false,
      text: "The browser couldn’t load the test file through the gateway. Check that the Worker runs at this address, that its GATEWAY_SECRET is the secret entered here, and that its MEDIA binding names this bucket. The Worker’s /health address lists what it’s missing.",
    };
  }
  if (cors && cors !== "ok") {
    return { ok: false, text: "The file loads, but the gateway doesn’t let this site read it (CORS): add this page’s address to the Worker’s ALLOWED_ORIGINS. The player processes sound in the browser, so playback would be silent or fall back to streaming through Sonara." };
  }
  return { ok: true, text: "Playback through the gateway works in this browser." };
}
