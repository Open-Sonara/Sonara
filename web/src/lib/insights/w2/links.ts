/**
 * Sonara Insights (Phase 43), W2: addresses of the pages about one track, artist or album, of what they are in the library,
 * and of Time Machine's pages for the same days. Links carry the period that is shown, so a page opens at the same days.
 * Not desktop-synced; no `next/*` imports.
 */
import { timeMachinePageBuilt, type TimeMachinePageKey } from "@/lib/timemachine/nav";
import { periodParts } from "../period";
import type { CompareTo, Period } from "../types";

/** What has a page of its own here. */
export type One = "track" | "artist" | "album";

const PAGES: Record<One, string> = { track: "/insights/tracks", artist: "/insights/artists", album: "/insights/albums" };

/** `?period=…&compare=…` of what is shown; "" for nothing. */
export function search(period: Period | null, compare?: CompareTo | null, more: Record<string, string | null | undefined> = {}): string {
  const out = new URLSearchParams();
  for (const [name, value] of Object.entries(more)) if (value) out.set(name, value);
  if (period) for (const [name, value] of Object.entries(periodParts(period))) if (value) out.set(name, value);
  if (compare) out.set("compare", compare);
  const text = out.toString();
  return text ? `?${text}` : "";
}

/** The page about one track (by id or key), artist or album. */
export function oneHref(kind: One, id: string, period: Period | null = null, compare: CompareTo | null = null): string {
  return `${PAGES[kind]}/${encodeURIComponent(id)}${search(period, compare)}`;
}

export function comparedHref(ids: readonly string[], period: Period | null = null): string {
  const out = new URLSearchParams(search(period));
  for (const id of ids) out.append("ids", id);
  return `/insights/artists/compare${out.size ? `?${out}` : ""}`;
}

/** "t:<id>" is in the library; "x:…" (an import that matched nothing) and "s:…" (deleted) aren't. */
export function inLibrary(trackKey: string): string | null {
  if (/^[xs]:/.test(trackKey)) return null;
  return trackKey.startsWith("t:") ? trackKey.slice(2) : trackKey;
}

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const LIBRARY: Record<string, (id: string) => string> = {
  track: (id) => `/tracks/${id}`,
  artist: (id) => `/artists/${id}`,
  featured_artist: (id) => `/artists/${id}`,
  album: (id) => `/albums/${id}`,
  genre: (id) => `/genres/${id}`,
  subgenre: (id) => `/genres/${id}`,
  mood: (id) => `/moods/${id}`,
  work: (id) => `/compositions/${id}`,
  playlist: (id) => `/playlists/${id}`,
  collection: (id) => `/collections/${id}`,
};

/** Where something a play has is in the library; null when it has no page there. */
export function libraryHref(dimension: string, id: string | null): string | null {
  if (!id) return null;
  if (dimension === "language") return /^[a-z]{2,3}$/i.test(id) ? `/languages/${id}` : null;
  if (dimension === "version_type") return id === "none" ? null : `/versions/${encodeURIComponent(id)}`;
  const at = dimension === "track" ? inLibrary(id) : id;
  return at && UUID.test(at) ? (LIBRARY[dimension]?.(at) ?? null) : null;
}

/** A page of Time Machine, when it's built; `spec`: the period as its pages write it. */
export function timeMachineHref(page: TimeMachinePageKey, href: string): string | null {
  return timeMachinePageBuilt(page) ? href : null;
}
