/**
 * Sonara Quality (Phase 36): the Quality center's sections (§52.30), in the spec's order, and who builds each. A
 * section is listed only once its page works: its owner adds the key to their own `built/<area>.ts` (never this
 * file), so nothing unbuilt is ever shown.
 *
 *   Overview              /quality                       QX  built/experience.ts
 *   Audio Health          /quality/health                QA  built/analysis.ts
 *   Quality Profiles      /quality/profiles              QP  built/profiles.ts
 *   Available Upgrades    /quality/upgrades              QU  built/upgrades.ts
 *   Temporary Fallbacks   /quality/fallbacks             QU
 *   Quality Watchlist     /quality/watchlist             QU
 *   Suspected Transcodes  /quality/suspected-transcodes  QA
 *   Corrupted Recordings  /quality/corrupted             QA
 *   Mastering Comparison  /quality/mastering            QU (the list; the side-by-side view is QX's /quality/compare)
 *   Analysis Queue        /quality/analysis              QA
 *   Backup Manager        /quality/backups               QL  built/lifecycle.ts
 *   Upgrade History       /quality/history               QX
 *   Storage Optimization  /quality/storage               QS  built/streaming.ts
 *   Settings              /quality/settings              QP (administrators: system.manage)
 *
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as ANALYSIS } from "./built/analysis";
import { BUILT as EXPERIENCE } from "./built/experience";
import { BUILT as LIFECYCLE } from "./built/lifecycle";
import { BUILT as PROFILES } from "./built/profiles";
import { BUILT as STREAMING } from "./built/streaming";
import { BUILT as UPGRADES } from "./built/upgrades";

export type QualityPageKey =
  | "overview"
  | "audio-health"
  | "profiles"
  | "upgrades"
  | "fallbacks"
  | "watchlist"
  | "suspected-transcodes"
  | "corrupted"
  | "mastering"
  | "analysis-queue"
  | "backups"
  | "history"
  | "storage"
  | "settings";

export type QualityOwner = "QA" | "QP" | "QU" | "QL" | "QS" | "QX";

export interface QualitySection {
  key: QualityPageKey;
  href: string;
  label: string;
  owner: QualityOwner;
  /** Shown only to people with this permission (quality.use is checked for the whole center). */
  permission?: Permission;
}

export const QUALITY_SECTIONS: readonly QualitySection[] = [
  { key: "overview", href: "/quality", label: "Overview", owner: "QX" },
  { key: "audio-health", href: "/quality/health", label: "Audio health", owner: "QA" },
  { key: "profiles", href: "/quality/profiles", label: "Quality profiles", owner: "QP" },
  { key: "upgrades", href: "/quality/upgrades", label: "Available upgrades", owner: "QU" },
  { key: "fallbacks", href: "/quality/fallbacks", label: "Temporary fallbacks", owner: "QU" },
  { key: "watchlist", href: "/quality/watchlist", label: "Quality watchlist", owner: "QU" },
  { key: "suspected-transcodes", href: "/quality/suspected-transcodes", label: "Suspected transcodes", owner: "QA" },
  { key: "corrupted", href: "/quality/corrupted", label: "Corrupted recordings", owner: "QA" },
  { key: "mastering", href: "/quality/mastering", label: "Mastering comparison", owner: "QU" },
  { key: "analysis-queue", href: "/quality/analysis", label: "Analysis queue", owner: "QA" },
  { key: "backups", href: "/quality/backups", label: "Backup manager", owner: "QL" },
  { key: "history", href: "/quality/history", label: "Upgrade history", owner: "QX" },
  { key: "storage", href: "/quality/storage", label: "Storage optimization", owner: "QS" },
  { key: "settings", href: "/quality/settings", label: "Settings", owner: "QP", permission: "system.manage" },
];

/** The pages that work on this build (each area's `built/<area>.ts`). */
export const BUILT_PAGES: ReadonlySet<QualityPageKey> = new Set([...ANALYSIS, ...PROFILES, ...UPGRADES, ...LIFECYCLE, ...STREAMING, ...EXPERIENCE]);

/**
 * Whether someone may open the Quality center at all: `quality.use`, which every Quality read on the server needs
 * (`quality.manage` alone doesn't imply it; the built-in roles with it have both).
 */
export function canUseQuality(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "quality.use");
}

/** The sections to list for a person: built pages they may open, in the spec's order. */
export function visibleSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<QualityPageKey> = BUILT_PAGES): QualitySection[] {
  if (!canUseQuality(user)) return [];
  return QUALITY_SECTIONS.filter((s) => built.has(s.key) && (!s.permission || hasPermission(user, s.permission)));
}

/** Which section a path belongs to (the longest matching href; the overview is `/quality` exactly). */
export function activeQualitySection(pathname: string, sections: readonly QualitySection[]): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === "/quality") return sections.some((s) => s.href === "/quality") ? "/quality" : null;
  const match = sections
    .filter((s) => s.href !== "/quality" && (path === s.href || path.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}
