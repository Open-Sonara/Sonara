/**
 * Sonara Blend (Phase 42), guests (BQ): the calls of the page for people without an account (`/api/v1/public/blends`,
 * docs/API.md, "Guests"). On purpose not the app's shared client: no cookies, no CSRF token, no "you were signed out".
 * A link's token travels in the body, a guest's own in the header `X-Blend-Guest`; neither is ever part of an address.
 * Not desktop-synced; no `next/*` imports.
 */
import { ApiError, apiErrorFromResponse, isApiError } from "@/lib/api/errors";
import type { ISODateTime } from "@/lib/api/types";

const BASE = "/api/v1/public/blends";
/** What the server takes of a pasted list or a file, in characters. */
export const MAX_IMPORT_CHARACTERS = 250_000;
export const MAX_ARTISTS = 50;
export const MAX_GENRES = 30;
export const MAX_NAME = 32;

/** What a guest decides about themselves. */
export interface GuestChoices {
  attribution: boolean;
  compatibility: boolean;
  anonymous: boolean;
}

/** What a guest link leads to, before anything is agreed to. `ref` is the same for every link to one Blend. */
export interface GuestInvitation {
  ref: string;
  name: string;
  cover: string[];
  until: ISODateTime;
  full: boolean;
  votes: boolean;
  consent_version: number;
  /** What the host would like. Nothing is on until the guest says so. */
  asked: { attribution: boolean; compatibility: boolean };
}

export interface GuestArtist {
  name: string;
  ref?: string;
}

export interface GuestAnswers {
  discovery: "familiar" | "new" | null;
  energy: "calm" | "energetic" | null;
  versions: "original" | "any" | null;
  explicit: "any" | "clean" | null;
  decades: number[];
  languages: string[];
}

export interface GuestMusic {
  artists: GuestArtist[];
  genres: string[];
  answers: GuestAnswers;
  list_tracks: number;
  profile: boolean;
  ratings: number;
}

export interface GuestMe {
  blend: { ref: string; name: string; cover: string[] };
  /** As they typed it; empty while anonymous. */
  name: string;
  choices: GuestChoices;
  until: ISODateTime;
  can_vote: boolean;
  playlist_at: ISODateTime | null;
  music: GuestMusic;
}

export interface GuestOptions {
  genres: { slug: string; name: string; parent: string | null }[];
  decades: number[];
  languages: string[];
}

export interface GuestTrack {
  ref: string;
  title: string;
  artists: GuestArtist[];
  album: string | null;
  cover: string | null;
  duration_ms: number | null;
  rating: number | null;
  /** There because of what this guest entered. */
  for_you: boolean;
}

export interface GuestTracks {
  items: GuestTrack[];
  next: number | null;
}

export type GuestVoteValue = "approve" | "reject";

export interface GuestVote {
  ref: string;
  title: string;
  artists: GuestArtist[];
  cover: string | null;
  /** Another version of a track that is in the playlist. */
  version: boolean;
  vote: GuestVoteValue | null;
  outcome: "open" | "in" | "out" | "undecided";
}

export interface GuestJoin {
  token: string;
  name: string;
  choices: GuestChoices;
  consent_version: number;
}

export interface GuestMusicChanges {
  artists?: GuestArtist[];
  genres?: string[];
  answers?: GuestAnswers;
  clear?: ("list" | "profile" | "ratings")[];
}

interface Call {
  token?: string;
  body?: unknown;
  signal?: AbortSignal;
}

async function call<T>(method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE", path: string, { token, body, signal }: Call = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (token) headers["X-Blend-Guest"] = token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  let text: string;
  try {
    response = await fetch(`${BASE}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
    });
    text = response.status === 204 ? "" : await response.text();
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError({ status: 0, code: "network_error", message: "Couldn’t reach the server. Check your connection and try again." });
  }
  let parsed: unknown = null;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    // Not from Sonara (a gateway's error page): the status says enough.
  }
  if (!response.ok) throw apiErrorFromResponse(response.status, parsed, response.headers);
  return parsed as T;
}

export const guestApi = {
  invitation: (link: string, signal?: AbortSignal) => call<GuestInvitation>("POST", "/invitation", { body: { token: link }, signal }),
  /** Joining. The answer holds the guest's own token, this once. */
  join: (body: GuestJoin) => call<{ token: string; me: GuestMe }>("POST", "/join", { body: { ...body, agree: true } }),
  me: (token: string, signal?: AbortSignal) => call<GuestMe>("GET", "/me", { token, signal }),
  update: (token: string, changes: Partial<GuestChoices> & { name?: string }) => call<GuestMe>("PATCH", "/me", { token, body: changes }),
  /** Leaves, and deletes everything the guest gave. */
  leave: (token: string) => call<void>("DELETE", "/me", { token }),
  options: (token: string, signal?: AbortSignal) => call<GuestOptions>("GET", "/me/options", { token, signal }),
  saveMusic: (token: string, changes: GuestMusicChanges) => call<GuestMe>("PATCH", "/me/music", { token, body: changes }),
  importMusic: (token: string, text: string) =>
    call<{ kind: "list" | "profile"; tracks: number; skipped: number; me: GuestMe }>("POST", "/me/music/import", { token, body: { text } }),
  tracks: (token: string, after: number, signal?: AbortSignal) => call<GuestTracks>("GET", `/me/tracks?after=${after}&limit=50`, { token, signal }),
  rate: (token: string, ref: string, rating: number | null) => call<void>("PUT", "/me/ratings", { token, body: { ref, rating } }),
  votes: (token: string, signal?: AbortSignal) => call<{ can_vote: boolean; items: GuestVote[] }>("GET", "/me/votes", { token, signal }),
  vote: (token: string, ref: string, vote: GuestVoteValue | null) => call<void>("PUT", "/me/votes", { token, body: { ref, vote } }),
};

/** The query keys. They hold no token: `ref` names the Blend. */
export const guestKeys = {
  me: (ref: string) => ["blend-guest", ref, "me"] as const,
  options: (ref: string) => ["blend-guest", ref, "options"] as const,
  tracks: (ref: string, playlistAt: ISODateTime | null) => ["blend-guest", ref, "tracks", playlistAt] as const,
  votes: (ref: string) => ["blend-guest", ref, "votes"] as const,
};

/** The guest's access is over: expired, taken back, or left elsewhere (one answer for all of them). */
export function accessEnded(error: unknown): boolean {
  return isApiError(error) && error.status === 401;
}

/** The access is there, but the Blend can't be used now: it ended, or guests, Blend or the server are off. */
export function accessClosed(error: unknown): boolean {
  return isApiError(error) && (error.status === 503 || ["blend_archived", "guests_disabled", "blends_disabled"].includes(error.code));
}

/** Query retries: twice when the network or the server failed, never after a refusal. */
export function retryGuest(failures: number, error: unknown): boolean {
  if (accessClosed(error) || (isApiError(error) && error.status >= 400 && error.status < 500)) return false;
  return failures < 2;
}
