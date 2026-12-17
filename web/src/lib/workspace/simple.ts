import type { LucideIcon } from "lucide-react";
import type { LibraryEntry, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { FEATURES, type FeatureKey } from "@/lib/features";

export interface SimpleNavItem {
  key: FeatureKey;
  label: string;
  href: string;
  icon: LucideIcon;
}

/**
 * The simple sidebar's main pages, in this order: Home, Search, Discover, Library, Genres & moods, Imports.
 * Routes, icons and permissions come from the app's navigation model; only the labels are the simple style's own.
 */
const SIMPLE_NAV: { key: FeatureKey; label?: string }[] = [
  { key: "home" },
  { key: "search" },
  { key: "discover" },
  { key: "library", label: "Library" },
  { key: "genres", label: "Genres & moods" },
  { key: "imports" },
];

export function simpleNavItems(user: Pick<User, "permissions"> | null | undefined): SimpleNavItem[] {
  return SIMPLE_NAV.flatMap(({ key, label }) => {
    const feature = FEATURES[key];
    if (feature.phase !== null) return [];
    if (feature.permission && !hasPermission(user, feature.permission)) return [];
    return [{ key, label: label ?? feature.label, href: feature.href, icon: feature.icon }];
  });
}

/** Which main page a path belongs to (the longest matching route), so exactly one item is highlighted. */
export function activeNavKey(items: Pick<SimpleNavItem, "key" | "href">[], pathname: string): FeatureKey | null {
  let best: { key: FeatureKey; length: number } | null = null;
  for (const item of items) {
    const matches = item.href === "/" ? pathname === "/" : pathname === item.href || pathname.startsWith(`${item.href}/`);
    if (matches && (!best || item.href.length > best.length)) best = { key: item.key, length: item.href.length };
  }
  return best?.key ?? null;
}

const PLAYLIST_KINDS = new Set(["liked", "playlist", "smart_playlist", "blend"]);

/**
 * The "Playlists" list: Liked Songs first, then every playlist in Your Library (your own, shared with you, saved)
 * and every Blend you're in, by name. Folders aren't shown; playlists inside them are listed like the others.
 */
export function simplePlaylists(entries: LibraryEntry[]): LibraryEntry[] {
  const seen = new Set<string>();
  const playlists = entries.filter((e) => PLAYLIST_KINDS.has(e.kind) && !e.hidden && !seen.has(e.key) && seen.add(e.key));
  const liked = playlists.filter((e) => e.kind === "liked");
  const rest = playlists.filter((e) => e.kind !== "liked").sort((a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base", numeric: true }));
  return [...liked, ...rest];
}

/** Arrow keys, Home and End move between the sidebar's links (Tab still works as usual). */
export function nextFocusIndex(key: string, current: number, count: number): number | null {
  if (count === 0) return null;
  switch (key) {
    case "ArrowDown":
      return current < 0 ? 0 : Math.min(count - 1, current + 1);
    case "ArrowUp":
      return current < 0 ? count - 1 : Math.max(0, current - 1);
    case "Home":
      return 0;
    case "End":
      return count - 1;
    default:
      return null;
  }
}
