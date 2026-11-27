import type { SpotifyPlaylist, SpotifyStatus } from "@/lib/api/types";
import { errorMessage, isApiError } from "@/lib/api/errors";

const SPOTIFY_HOST = /^(open|play)\.spotify\.com$/i;

function parseUrl(value: string): URL | null {
  try {
    return new URL(value.trim());
  } catch {
    return null;
  }
}

/** Any Spotify web link or `spotify:` URI. */
export function isSpotifyLink(value: string): boolean {
  const text = value.trim();
  if (/^spotify:/i.test(text)) return true;
  const url = parseUrl(text);
  return Boolean(url && /^https?:$/.test(url.protocol) && SPOTIFY_HOST.test(url.hostname));
}

/** The playlist id from a Spotify playlist link (`/playlist/…`, `/intl-xx/playlist/…`, `spotify:playlist:…`). */
export function spotifyPlaylistId(value: string): string | null {
  const text = value.trim();
  const uri = /^spotify:(?:user:[^:]+:)?playlist:([A-Za-z0-9]{10,40})$/i.exec(text);
  if (uri) return uri[1];
  const url = parseUrl(text);
  if (!url || !/^https?:$/.test(url.protocol) || !SPOTIFY_HOST.test(url.hostname)) return null;
  const match = /^\/(?:intl-[a-z-]+\/)?(?:embed\/)?playlist\/([A-Za-z0-9]{10,40})\/?$/i.exec(url.pathname);
  return match ? match[1] : null;
}

export function isSpotifyPlaylistLink(value: string): boolean {
  return spotifyPlaylistId(value) !== null;
}

export type SpotifyCallbackResult = { kind: "connected" } | { kind: "error"; message: string } | null;

/** Reads `?spotify=connected` / `?spotify=error&message=…` set by the OAuth callback redirect. */
export function spotifyCallbackResult(params: Pick<URLSearchParams, "get">): SpotifyCallbackResult {
  const value = params.get("spotify");
  if (value === "connected") return { kind: "connected" };
  if (value === "error") {
    const message = params.get("message")?.trim();
    return { kind: "error", message: message || "Spotify didn’t complete the connection. Try again." };
  }
  return null;
}

/** Empty clears the client ID; otherwise 32 hexadecimal characters. */
export function validateClientId(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  if (!/^[0-9a-f]{32}$/i.test(text)) return "A Spotify client ID is 32 hexadecimal characters (0–9, a–f).";
  return null;
}

/** Empty uses the default; otherwise https:// or a loopback http address. */
export function validateRedirectUri(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  const url = parseUrl(text);
  if (!url) return "Enter a full address, e.g. https://music.example.com/api/v1/integrations/spotify/callback.";
  if (url.protocol === "https:") return null;
  if (url.protocol === "http:" && (url.hostname === "127.0.0.1" || url.hostname === "[::1]")) return null;
  return "Spotify only accepts https:// addresses or a loopback address such as http://127.0.0.1:8080/….";
}

export type SpotifyAccountState = "not_configured" | "disconnected" | "error" | "connected";

export function spotifyAccountState(status: Pick<SpotifyStatus, "configured" | "connected" | "account">): SpotifyAccountState {
  if (!status.configured) return "not_configured";
  if (status.account?.status === "error") return "error";
  if (status.connected && status.account) return "connected";
  return "disconnected";
}

export const MONITOR_RESTRICTION =
  "Spotify only lets apps read playlists you own or collaborate on (2026 API rules). For playlists you follow, upload a data export instead.";

/** Why a playlist can't be imported or monitored, or null when it can. */
export function playlistRestriction(playlist: Pick<SpotifyPlaylist, "can_monitor">): string | null {
  return playlist.can_monitor ? null : MONITOR_RESTRICTION;
}

export function playlistOwnerLabel(playlist: Pick<SpotifyPlaylist, "is_owner" | "collaborative" | "owner_name">): string {
  if (playlist.is_owner) return playlist.collaborative ? "Yours · collaborative" : "Yours";
  if (playlist.collaborative) return `Collaborative · by ${playlist.owner_name ?? "someone else"}`;
  return `By ${playlist.owner_name ?? "someone else"}`;
}

/** Checks the pasted address of the page Spotify redirected to (the loopback fallback). */
export function validateCallbackAddress(value: string): string | null {
  const text = value.trim();
  if (!text) return "Paste the address of the page Spotify opened.";
  const url = parseUrl(text);
  if (!url || !/^https?:$/.test(url.protocol)) return "Paste the full address, starting with http:// or https://.";
  if (!url.searchParams.get("state") || !(url.searchParams.get("code") || url.searchParams.get("error"))) {
    return "That address doesn’t contain Spotify’s sign-in details. It should include “?code=…&state=…”.";
  }
  return null;
}

const capitalize = (text: string) => (text ? text[0].toUpperCase() + text.slice(1) : text);

/**
 * The most specific message for a failed Spotify call: the backend puts the
 * explanation (not connected, access revoked, playlist not readable) in a
 * field error such as `spotify`, `url` or `spotify_client_id`.
 */
export function spotifyErrorMessage(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const fields = error.fieldErrors;
    const specific = fields.spotify ?? fields.url ?? fields.spotify_client_id ?? Object.values(fields)[0];
    if (specific) return capitalize(specific);
  }
  return errorMessage(error, fallback);
}
