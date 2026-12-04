/**
 * Sonara Collections (Phase 35): the sections of the Collections center (§51.25), in the spec's order. A section is
 * listed only once its page works; each builder adds its own entries at their place (contracts.md "Web"):
 *
 *   Overview            /collections            B5
 *   My collections      /collections/mine       core
 *   Artists             /collections/artists    B2
 *   Albums              /collections/albums     B1
 *   Missing recordings  /collections/missing    B3
 *   Missing originals   /library/missing-originals  (Phase 33's page)
 *   Missing videos      /collections/videos     B5
 *   Monitored releases  /collections/releases   B2
 *   Upcoming releases   /collections/upcoming   B2
 *   Review queue        /collections/review     B3
 *   Acquisition history /collections/history    B3
 *   Ignored items       /collections/ignored    B3
 *   Collection profiles /collections/profiles   B2
 *   Settings            /collections/settings   B2
 */
import type { Permission } from "@/lib/api/types";

export interface CollectionSection {
  href: string;
  label: string;
  /** Shown only to people with this permission (collections.use is checked for the whole center). */
  permission?: Permission;
}

export const COLLECTION_SECTIONS: CollectionSection[] = [
  { href: "/collections", label: "Overview" },
  { href: "/collections/mine", label: "My collections" },
  { href: "/collections/artists", label: "Artists" },
  { href: "/collections/albums", label: "Albums", permission: "library.view" },
  { href: "/collections/missing", label: "Missing recordings" },
  { href: "/library/missing-originals", label: "Missing originals", permission: "library.view" },
  { href: "/collections/videos", label: "Missing videos" },
  { href: "/collections/releases", label: "Monitored releases" },
  { href: "/collections/upcoming", label: "Upcoming releases" },
  { href: "/collections/review", label: "Review queue" },
  { href: "/collections/history", label: "Acquisition history" },
  { href: "/collections/ignored", label: "Ignored items" },
  { href: "/collections/profiles", label: "Collection profiles" },
  // Everyone sees their own preferences here; the server's limits are editable only with acquisition.manage.
  { href: "/collections/settings", label: "Settings" },
];

const UUID_PATH = /^\/collections\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(\/|$)/i;

/** Which section a path belongs to: a collection's own page is part of My collections; the overview is `/collections` exactly. */
export function activeCollectionSection(pathname: string, sections: CollectionSection[] = COLLECTION_SECTIONS): string | null {
  if (UUID_PATH.test(pathname)) return "/collections/mine";
  if (pathname === "/collections" || pathname === "/collections/") return sections.some((s) => s.href === "/collections") ? "/collections" : null;
  const match = sections
    .filter((s) => pathname === s.href || (s.href !== "/collections" && pathname.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}
