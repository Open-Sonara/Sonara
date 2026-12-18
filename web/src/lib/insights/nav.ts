/**
 * Sonara Insights (Phase 43): the pages of the center (decisions §19), who may open them and who builds each. A page is
 * listed only once it works: its builder turns it on in `built/w<n>.ts` (never in this file), so nothing unbuilt is ever
 * shown or linked.
 *
 *   Yours    Overview      /insights                W1 (the foundation's first version)
 *            Listening     /insights/listening      W1 (the heatmap and sessions too)
 *            Tracks        /insights/tracks         W2
 *            Artists       /insights/artists        W2
 *            Albums        /insights/albums         W2
 *            Genres        /insights/genres         W2
 *            Taste         /insights/taste          W2
 *            Discovery     /insights/discovery      W2
 *            History       /insights/history        W1
 *            Library       /insights/library        W3
 *            Quality       /insights/quality        W3   quality.use
 *            Dashboards    /insights/dashboards     W4
 *            Reports       /insights/reports        W4
 *            Settings      /insights/settings       W5 (the foundation's first version; also while Insights is off)
 *   Server   Storage       /insights/storage        W3   storage.manage
 *            Bandwidth     /insights/bandwidth      W3   storage.manage
 *            Costs         /insights/costs          W3   storage.manage
 *            Acquisition   /insights/acquisition    W3   acquisition.manage, or acquisition.request for one's own
 *            Automation    /insights/automation     W3   flow.manage, or flow.use for one's own
 *            Server        /insights/server         W3   system.view
 *   Not listed, linked from pages: /insights/compare (W1), /insights/achievements (W2), /insights/devices (W3),
 *   /insights/exports (W4), /insights/shared (W5).
 *
 * The whole center needs `library.stream`. Pages live in `app/(app)/insights/`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasAnyPermission, hasPermission } from "@/lib/auth/permissions";
import { BUILT as W1 } from "./built/w1";
import { BUILT as W2 } from "./built/w2";
import { BUILT as W3 } from "./built/w3";
import { BUILT as W4 } from "./built/w4";
import { BUILT as W5 } from "./built/w5";

export type InsightsPageKey = keyof typeof W1 | keyof typeof W2 | keyof typeof W3 | keyof typeof W4 | Exclude<keyof typeof W5, "retention">;
/** Pages, and parts of pages with a switch of their own. */
export type InsightsBuiltKey = InsightsPageKey | "retention";

export interface InsightsPage {
  key: InsightsPageKey;
  href: string;
  label: string;
  owner: "W1" | "W2" | "W3" | "W4" | "W5";
  /** Where it's listed; null: only linked from other pages. */
  group: "yours" | "server" | null;
  /** Any of these, besides `library.stream` (left out: nothing more). */
  permissions?: readonly Permission[];
}

export const INSIGHTS_HOME = "/insights";
export const INSIGHTS_SETTINGS = "/insights/settings";

export const INSIGHTS_PAGES: readonly InsightsPage[] = [
  { key: "overview", href: INSIGHTS_HOME, label: "Overview", owner: "W1", group: "yours" },
  { key: "listening", href: "/insights/listening", label: "Listening", owner: "W1", group: "yours" },
  { key: "tracks", href: "/insights/tracks", label: "Tracks", owner: "W2", group: "yours" },
  { key: "artists", href: "/insights/artists", label: "Artists", owner: "W2", group: "yours" },
  { key: "albums", href: "/insights/albums", label: "Albums", owner: "W2", group: "yours" },
  { key: "genres", href: "/insights/genres", label: "Genres", owner: "W2", group: "yours" },
  { key: "taste", href: "/insights/taste", label: "Taste", owner: "W2", group: "yours" },
  { key: "discovery", href: "/insights/discovery", label: "Discovery", owner: "W2", group: "yours" },
  { key: "history", href: "/insights/history", label: "History", owner: "W1", group: "yours" },
  { key: "library", href: "/insights/library", label: "Library", owner: "W3", group: "yours" },
  { key: "quality", href: "/insights/quality", label: "Quality", owner: "W3", group: "yours", permissions: ["quality.use"] },
  { key: "dashboards", href: "/insights/dashboards", label: "Dashboards", owner: "W4", group: "yours" },
  { key: "reports", href: "/insights/reports", label: "Reports", owner: "W4", group: "yours" },
  { key: "settings", href: INSIGHTS_SETTINGS, label: "Settings", owner: "W5", group: "yours" },
  { key: "storage", href: "/insights/storage", label: "Storage", owner: "W3", group: "server", permissions: ["storage.manage"] },
  { key: "bandwidth", href: "/insights/bandwidth", label: "Bandwidth", owner: "W3", group: "server", permissions: ["storage.manage"] },
  { key: "costs", href: "/insights/costs", label: "Costs", owner: "W3", group: "server", permissions: ["storage.manage"] },
  { key: "acquisition", href: "/insights/acquisition", label: "Acquisition", owner: "W3", group: "server", permissions: ["acquisition.manage", "acquisition.request"] },
  { key: "automation", href: "/insights/automation", label: "Automation", owner: "W3", group: "server", permissions: ["flow.manage", "flow.use"] },
  { key: "server", href: "/insights/server", label: "Server", owner: "W3", group: "server", permissions: ["system.view"] },
  { key: "compare", href: "/insights/compare", label: "Compare", owner: "W1", group: null },
  { key: "achievements", href: "/insights/achievements", label: "Achievements", owner: "W2", group: null },
  { key: "devices", href: "/insights/devices", label: "Devices", owner: "W3", group: null },
  { key: "exports", href: "/insights/exports", label: "Exports", owner: "W4", group: null },
  { key: "shared", href: "/insights/shared", label: "Shared", owner: "W5", group: null },
];

/** What works on this build. */
export const BUILT_PAGES: ReadonlySet<InsightsBuiltKey> = new Set(
  Object.entries({ ...W1, ...W2, ...W3, ...W4, ...W5 })
    .filter(([, on]) => on)
    .map(([key]) => key as InsightsBuiltKey),
);

/** Whether a page is built (for links into it, and for settings that only matter there). */
export function insightsPageBuilt(key: InsightsBuiltKey, built: ReadonlySet<InsightsBuiltKey> = BUILT_PAGES): boolean {
  return built.has(key);
}

type Who = Pick<User, "permissions"> | null | undefined;

/** Whether someone may open Insights at all (their own numbers need no more than `library.stream`). */
export function canUseInsights(user: Who): boolean {
  return hasPermission(user, "library.stream");
}

/** Whether someone may open a page: it's built, and they hold what it needs. */
export function canOpenPage(user: Who, key: InsightsPageKey, built: ReadonlySet<InsightsBuiltKey> = BUILT_PAGES): boolean {
  const page = INSIGHTS_PAGES.find((p) => p.key === key);
  return Boolean(page) && built.has(key) && canUseInsights(user) && (!page?.permissions || hasAnyPermission(user, page.permissions));
}

/** The pages to list for a person, in order, in their two groups. */
export function visibleInsightsPages(user: Who, built: ReadonlySet<InsightsBuiltKey> = BUILT_PAGES): { yours: InsightsPage[]; server: InsightsPage[] } {
  const shown = INSIGHTS_PAGES.filter((p) => canOpenPage(user, p.key, built));
  return { yours: shown.filter((p) => p.group === "yours"), server: shown.filter((p) => p.group === "server") };
}

/** The page a path belongs to: the longest href that is the path or above it. The overview matches only itself. */
export function activeInsightsPage(pathname: string): InsightsPage | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  return (
    INSIGHTS_PAGES.filter((p) => path === p.href || (p.href !== INSIGHTS_HOME && path.startsWith(`${p.href}/`))).sort((a, b) => b.href.length - a.href.length)[0] ?? null
  );
}
