/**
 * Sonara Watch (Phase 37): the Watch center's sections (§53.33), in the spec's order, and who builds each. A section
 * is listed only once its page works: its owner adds the key to their own `built/<area>.ts` (never this file), so
 * nothing unbuilt is ever shown.
 *
 *   Overview                 /watch                WX  built/center.ts
 *   Release Radar            /watch/radar          WD  built/discovery.ts
 *   Upcoming releases        /watch/upcoming       WN  built/notify.ts   (moved from /collections/upcoming)
 *   Release calendar         /watch/calendar       WN
 *   Discovery Inbox          /watch/inbox          WD
 *   Monitored artists        /watch/artists        WX                    (moved from /collections/artists)
 *   Monitored releases       /watch/releases       WX                    (moved from /collections/releases)
 *   Monitored compositions   /watch/compositions   WS  built/sources.ts
 *   External playlists       /watch/playlists      WM  built/media.ts
 *   Discovery searches       /watch/searches       WS                    (the spec's "Custom watchlists")
 *   Labels, credits and feeds /watch/targets       WS                    (labels, credit roles, feeds, module types)
 *   Music videos             /watch/videos         WM                    (watched channels too)
 *   Activity                 /watch/activity       WX
 *   Notifications            /watch/notifications  WN
 *   Monitoring profiles      /watch/profiles       WP  built/automation.ts
 *   Provider status          /watch/providers      WE  built/engine.ts
 *   Settings                 /watch/settings       WX                    (composes each area's section)
 *
 * WR builds no section of its own (its data feeds the release page, calendar and lists): `built/release.ts` stays
 * empty unless it adds one here through the integrator. The release detail page `/watch/releases/[id]` is WX's.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as AUTOMATION } from "./built/automation";
import { BUILT as CENTER } from "./built/center";
import { BUILT as DISCOVERY } from "./built/discovery";
import { BUILT as ENGINE } from "./built/engine";
import { BUILT as MEDIA } from "./built/media";
import { BUILT as NOTIFY } from "./built/notify";
import { BUILT as RELEASE } from "./built/release";
import { BUILT as SOURCES } from "./built/sources";

export type WatchPageKey =
  | "overview"
  | "radar"
  | "upcoming"
  | "calendar"
  | "inbox"
  | "artists"
  | "releases"
  | "compositions"
  | "playlists"
  | "searches"
  | "targets"
  | "videos"
  | "activity"
  | "notifications"
  | "profiles"
  | "providers"
  | "settings";

export type WatchOwner = "WE" | "WR" | "WS" | "WM" | "WN" | "WD" | "WP" | "WX";

export interface WatchSection {
  key: WatchPageKey;
  href: string;
  label: string;
  owner: WatchOwner;
  /** Shown only to people with this permission (library.stream is checked for the whole center). */
  permission?: Permission;
}

export const WATCH_SECTIONS: readonly WatchSection[] = [
  { key: "overview", href: "/watch", label: "Overview", owner: "WX" },
  { key: "radar", href: "/watch/radar", label: "Release Radar", owner: "WD" },
  { key: "upcoming", href: "/watch/upcoming", label: "Upcoming releases", owner: "WN" },
  { key: "calendar", href: "/watch/calendar", label: "Release calendar", owner: "WN" },
  { key: "inbox", href: "/watch/inbox", label: "Discovery Inbox", owner: "WD" },
  { key: "artists", href: "/watch/artists", label: "Monitored artists", owner: "WX" },
  { key: "releases", href: "/watch/releases", label: "Monitored releases", owner: "WX", permission: "collections.use" },
  { key: "compositions", href: "/watch/compositions", label: "Monitored compositions", owner: "WS", permission: "collections.use" },
  { key: "playlists", href: "/watch/playlists", label: "External playlists", owner: "WM", permission: "imports.create" },
  { key: "searches", href: "/watch/searches", label: "Discovery searches", owner: "WS", permission: "collections.use" },
  { key: "targets", href: "/watch/targets", label: "Labels, credits and feeds", owner: "WS", permission: "collections.use" },
  { key: "videos", href: "/watch/videos", label: "Music videos", owner: "WM" },
  { key: "activity", href: "/watch/activity", label: "Activity", owner: "WX" },
  { key: "notifications", href: "/watch/notifications", label: "Notifications", owner: "WN" },
  { key: "profiles", href: "/watch/profiles", label: "Monitoring profiles", owner: "WP", permission: "collections.use" },
  { key: "providers", href: "/watch/providers", label: "Provider status", owner: "WE", permission: "collections.use" },
  { key: "settings", href: "/watch/settings", label: "Settings", owner: "WX" },
];

/** The pages that work on this build (each area's `built/<area>.ts`). */
export const BUILT_PAGES: ReadonlySet<WatchPageKey> = new Set([...ENGINE, ...RELEASE, ...SOURCES, ...MEDIA, ...NOTIFY, ...DISCOVERY, ...AUTOMATION, ...CENTER]);

/** Whether someone may open the Watch center at all: `library.stream`, which every personal Watch read needs. */
export function canUseWatch(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "library.stream");
}

/** The sections to list for a person: built pages they may open, in the spec's order. */
export function visibleWatchSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<WatchPageKey> = BUILT_PAGES): WatchSection[] {
  if (!canUseWatch(user)) return [];
  return WATCH_SECTIONS.filter((s) => built.has(s.key) && (!s.permission || hasPermission(user, s.permission)));
}

/** Which section a path belongs to (the longest matching href; the overview is `/watch` exactly). */
export function activeWatchSection(pathname: string, sections: readonly WatchSection[]): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === "/watch") return sections.some((s) => s.href === "/watch") ? "/watch" : null;
  const match = sections
    .filter((s) => s.href !== "/watch" && (path === s.href || path.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}
