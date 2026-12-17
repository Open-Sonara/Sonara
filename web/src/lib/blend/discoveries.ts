/**
 * Sonara Blend (Phase 42), W2: discoveries, music new to everyone in a Blend (docs/API.md, "Making playlists,
 * discoveries and past playlists" and "Collections, missing music and covers"; server `services/blend/discoveries.py`
 * and `api/v1/blends_library.py`). A discovery is a Blend track (`BlendItem`, `id` is the discovery's) with where it
 * was found, its votes in totals (never who) and, for music outside the library, what is known about it outside.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, User, UUID } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { blendKeys } from "./keys";
import type { BlendItem, BlendJob } from "./types";

const enc = encodeURIComponent;
const base = (id: UUID) => `/blends/${enc(id)}`;

export type DiscoveryStatus = "new" | "added" | "requested" | "available" | "rejected";
export type DiscoveryFilter = "open" | DiscoveryStatus;

export interface DiscoveryLink {
  provider: string;
  name: string;
  url: string;
}

export type Discovery = BlendItem & {
  id: UUID;
  status: DiscoveryStatus;
  source: { id: string; label: string };
  first_shown_at: ISODateTime;
  in_playlist: boolean;
  votes: { state: string; likes: number; dislikes: number; eligible: number };
  /** On your own wishlist. */
  saved: boolean;
  /** For music outside the library: what is known about it there. */
  outside: { recording_id: UUID; year: number | null; artwork_url: string | null; preview_url: string | null; links: DiscoveryLink[] } | null;
};

export interface DiscoveriesAnswer {
  items: Discovery[];
  hidden: number;
  next_cursor: string | null;
  /** Whether you may turn one down for everybody here. */
  can_reject: boolean;
  /** A search on its way. */
  job: BlendJob | null;
}

export interface RequestAnswer {
  state: "requested" | "already_requested" | "wishlist" | "in_library";
  id: UUID | null;
  message: string | null;
  status: DiscoveryStatus;
}

export const discoveriesApi = {
  list: (id: UUID, status: DiscoveryFilter = "open", cursor?: string | null) =>
    api.get<DiscoveriesAnswer>(`${base(id)}/discoveries`, { query: { status, cursor: cursor ?? undefined } }),
  search: (id: UUID) => api.post<{ job: BlendJob }>(`${base(id)}/discoveries`),
  reject: (id: UUID, discoveryId: UUID, body: { for_blend: boolean; for_me: boolean }) =>
    api.post<{ id: UUID; status: DiscoveryStatus }>(`${base(id)}/discoveries/${enc(discoveryId)}/reject`, body),
  unreject: (id: UUID, discoveryId: UUID) => api.delete<{ id: UUID; status: DiscoveryStatus }>(`${base(id)}/discoveries/${enc(discoveryId)}/reject`),
  save: (id: UUID, discoveryId: UUID) => api.post<{ wishlist_item_id: UUID; status: string }>(`${base(id)}/discoveries/${enc(discoveryId)}/save`),
  request: (id: UUID, discoveryId: UUID) => api.post<RequestAnswer>(`${base(id)}/discoveries/${enc(discoveryId)}/request`),
};

export const discoveryKeys = {
  list: (id: UUID, status: DiscoveryFilter) => [...blendKeys.discoveries(id), status] as const,
};

/**
 * Where a discovery is, for the person asking, in the API's words (in your library, stored remotely, not in your
 * library), and where outside it can be opened.
 */
export function whereText(item: Pick<Discovery, "availability" | "outside">): string {
  const here = item.availability.label || "Not in your library";
  const services = (item.outside?.links ?? []).map((l) => l.name).filter(Boolean);
  return services.length > 0 ? `${here} · known to ${[...new Set(services)].join(", ")}` : here;
}

/** What "Request it" will do for this person, said before they press it. */
export function requestPlan(user: Pick<User, "permissions"> | null | undefined): { label: string; note: string } {
  if (hasPermission(user, "acquisition.request")) {
    return {
      label: "Request it",
      note: "It’s requested in your name, with your limits and quality rules. Nobody here is told who asked.",
    };
  }
  return {
    label: "Put it on my wishlist",
    note: "Your account can’t request music, so it goes on your wishlist. Nobody here is told.",
  };
}

/** What became of a request, for a toast. */
export function requestDone(answer: RequestAnswer): string {
  if (answer.message) return answer.message;
  switch (answer.state) {
    case "requested":
      return "Requested.";
    case "already_requested":
      return "It was requested already.";
    case "wishlist":
      return "It’s on your wishlist.";
    default:
      return "It’s in the library.";
  }
}

/** "3 people like it so far" (null for none). */
export function likesText(votes: Discovery["votes"]): string | null {
  if (votes.likes <= 0) return null;
  const who = votes.likes === 1 ? "1 person likes it" : `${votes.likes.toLocaleString("en-US")} people like it`;
  return votes.eligible > 0 ? `${who} so far, of ${votes.eligible.toLocaleString("en-US")} who vote` : `${who} so far`;
}

/** The words for each status filter. */
export const DISCOVERY_FILTERS: readonly { id: DiscoveryFilter; label: string }[] = [
  { id: "open", label: "All open" },
  { id: "new", label: "New" },
  { id: "added", label: "In the playlist" },
  { id: "requested", label: "Requested" },
  { id: "available", label: "Arrived" },
  { id: "rejected", label: "Turned down" },
];

/** A discovery's status in words. */
export function statusText(status: DiscoveryStatus): string {
  return DISCOVERY_FILTERS.find((f) => f.id === status)?.label ?? status;
}
