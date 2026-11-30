import type { TidalStatus } from "@/lib/api/types";
import { errorMessage, isApiError } from "@/lib/api/errors";

export type TidalCallbackResult = { kind: "connected" } | { kind: "error"; message: string } | null;

/** Reads `?tidal=connected` / `?tidal=error&message=…` set by the OAuth callback redirect. */
export function tidalCallbackResult(params: Pick<URLSearchParams, "get">): TidalCallbackResult {
  const value = params.get("tidal");
  if (value === "connected") return { kind: "connected" };
  if (value === "error") {
    const message = params.get("message")?.trim();
    return { kind: "error", message: message || "TIDAL didn’t complete the connection. Try again." };
  }
  return null;
}

export type TidalAccountState = "not_configured" | "disconnected" | "expired" | "connected";

export function tidalAccountState(status: Pick<TidalStatus, "configured" | "connected" | "account">): TidalAccountState {
  if (!status.configured) return "not_configured";
  if (status.connected && status.account) return "connected";
  if (status.account) return "expired";
  return "disconnected";
}

/** Before anyone can connect, TIDAL needs an app's client ID and secret; administrators add them right in the card. */
export const TIDAL_NOT_SET_UP = {
  admin: "TIDAL isn’t set up on this server. Add the client ID and secret of an app you register at developer.tidal.com; then everyone can connect here.",
  other: "TIDAL isn’t set up on this server yet. An administrator needs to add TIDAL’s app credentials in Settings → Integrations → API keys.",
} as const;

/** Checks the pasted address of the page TIDAL redirected to (the fallback when the callback can't load). */
export function validateTidalCallback(value: string): string | null {
  const text = value.trim();
  if (!text) return "Paste the address of the page TIDAL opened.";
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return "Paste the full address, starting with http:// or https://.";
  }
  if (!/^https?:$/.test(url.protocol)) return "Paste the full address, starting with http:// or https://.";
  if (!url.searchParams.get("state") || !(url.searchParams.get("code") || url.searchParams.get("error"))) {
    return "That address doesn’t contain TIDAL’s sign-in details. It should include “?code=…&state=…”.";
  }
  return null;
}

const capitalize = (text: string) => (text ? text[0].toUpperCase() + text.slice(1) : text);

/** The backend puts TIDAL's explanation (not connected, expired, refused) in the `tidal` field error. */
export function tidalErrorMessage(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const fields = error.fieldErrors;
    const specific = fields.tidal ?? fields.url ?? Object.values(fields)[0];
    if (specific) return capitalize(specific);
  }
  return errorMessage(error, fallback);
}

/** "12 tracks · Road trip songs". */
export function tidalPlaylistMeta(playlist: { track_count: number | null; description: string }): string {
  return [playlist.track_count === null ? null : `${playlist.track_count.toLocaleString("en-US")} track${playlist.track_count === 1 ? "" : "s"}`, playlist.description.trim() || null]
    .filter(Boolean)
    .join(" · ");
}

export const TIDAL_CALLBACK_PATH = "/api/v1/integrations/tidal/callback";

/** Same rules as the server: https://, or a loopback address over http. */
export function validateTidalRedirect(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return `Enter a full address, e.g. https://music.example.com${TIDAL_CALLBACK_PATH}.`;
  }
  if (url.protocol === "https:") return null;
  if (url.protocol === "http:" && (url.hostname === "127.0.0.1" || url.hostname === "[::1]")) return null;
  return "TIDAL only accepts https:// addresses or a loopback address such as http://127.0.0.1:8080/….";
}
