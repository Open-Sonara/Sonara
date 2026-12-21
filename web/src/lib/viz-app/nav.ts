/**
 * Sonara Visualizer (Phase 44): the pages of the center (decisions §13), who may open them and who builds each. A page is
 * listed only once it works: its builder turns it on in `built/u<n>.ts` (never in this file), so nothing unbuilt is ever
 * shown or linked.
 *
 *   Presets                 /visualizer               U2 (the foundation's first version)
 *   Collections             /visualizer/collections   U2
 *   Rules                   /visualizer/rules         U2   visualizer.use
 *   Timelines               /visualizer/timelines     U4
 *   Displays and overlays   /visualizer/displays      U5   visualizer.use
 *   Lights                  /visualizer/lights        U5   for whom there is one, and administrators
 *   Settings                /visualizer/settings      U1   also while the Visualizer is off
 *   Not listed, linked from pages: /visualizer/edit/[ref] (U3).
 *
 * The whole center needs `library.stream`. Pages live in `app/(app)/visualizer/`. The parts without a page (the player's
 * view, saving pictures) have their switches there too.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasAnyPermission, hasPermission } from "@/lib/auth/permissions";
import { BUILT as U1 } from "./built/u1";
import { BUILT as U2 } from "./built/u2";
import { BUILT as U3 } from "./built/u3";
import { BUILT as U4 } from "./built/u4";
import { BUILT as U5 } from "./built/u5";
import type { PresetRef, VizCapabilities } from "./types";

/** Pages, and parts without a page of their own. */
export type VizBuiltKey = keyof typeof U1 | keyof typeof U2 | keyof typeof U3 | keyof typeof U4 | keyof typeof U5;
export type VizPageKey = Exclude<VizBuiltKey, "player" | "capture">;

export interface VizPage {
  key: VizPageKey;
  href: string;
  label: string;
  owner: "U1" | "U2" | "U3" | "U4" | "U5";
  /** False: only linked from other pages. */
  listed: boolean;
  /** Any of these, besides `library.stream` (left out: nothing more). */
  permissions?: readonly Permission[];
  /** Only when this server offers the part to you (`GET /visualizer/capabilities`), or you can change that. */
  part?: "lights";
}

export const VIZ_HOME = "/visualizer";
export const VIZ_SETTINGS = "/visualizer/settings";
/** The server's settings (`system.manage`). */
export const VIZ_SERVER_SETTINGS = "/settings/visualizer";

export const VIZ_PAGES: readonly VizPage[] = [
  { key: "presets", href: VIZ_HOME, label: "Presets", owner: "U2", listed: true },
  { key: "collections", href: "/visualizer/collections", label: "Collections", owner: "U2", listed: true },
  { key: "rules", href: "/visualizer/rules", label: "Rules", owner: "U2", listed: true, permissions: ["visualizer.use"] },
  { key: "timelines", href: "/visualizer/timelines", label: "Timelines", owner: "U4", listed: true },
  { key: "displays", href: "/visualizer/displays", label: "Displays and overlays", owner: "U5", listed: true, permissions: ["visualizer.use"] },
  { key: "lights", href: "/visualizer/lights", label: "Lights", owner: "U5", listed: true, part: "lights" },
  { key: "settings", href: VIZ_SETTINGS, label: "Settings", owner: "U1", listed: true },
  { key: "editor", href: "/visualizer/edit", label: "Editor", owner: "U3", listed: false, permissions: ["visualizer.use"] },
];

/** What works on this build. */
export const BUILT_PARTS: ReadonlySet<VizBuiltKey> = new Set(
  Object.entries({ ...U1, ...U2, ...U3, ...U4, ...U5 })
    .filter(([, on]) => on)
    .map(([key]) => key as VizBuiltKey),
);

/** Whether a page or part is built (for links to it, and for settings that only matter there). */
export function vizBuilt(key: VizBuiltKey, built: ReadonlySet<VizBuiltKey> = BUILT_PARTS): boolean {
  return built.has(key);
}

type Who = Pick<User, "permissions"> | null | undefined;

/** Whether someone may see the Visualizer at all. */
export function canUseVisualizer(user: Who): boolean {
  return hasPermission(user, "library.stream");
}

/** Whether someone may open a page: it's built, they hold what it needs, and there is something for them on it. */
export function canOpenVizPage(user: Who, key: VizPageKey, capabilities?: Pick<VizCapabilities, "lights" | "can_manage"> | null, built: ReadonlySet<VizBuiltKey> = BUILT_PARTS): boolean {
  const page = VIZ_PAGES.find((p) => p.key === key);
  if (!page || !built.has(key) || !canUseVisualizer(user)) return false;
  if (page.permissions && !hasAnyPermission(user, page.permissions)) return false;
  return !page.part || Boolean(capabilities?.[page.part]) || hasPermission(user, "system.manage");
}

/** The pages to list for a person, in order. */
export function visibleVizPages(user: Who, capabilities?: Pick<VizCapabilities, "lights" | "can_manage"> | null, built: ReadonlySet<VizBuiltKey> = BUILT_PARTS): VizPage[] {
  return VIZ_PAGES.filter((p) => p.listed && canOpenVizPage(user, p.key, capabilities, built));
}

/** The page a path belongs to: the longest href that is the path or above it. The presets match only themselves. */
export function activeVizPage(pathname: string): VizPage | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  return VIZ_PAGES.filter((p) => path === p.href || (p.href !== VIZ_HOME && path.startsWith(`${p.href}/`))).sort((a, b) => b.href.length - a.href.length)[0] ?? null;
}

const REF = /^(builtin:[a-z0-9][a-z0-9_-]{0,39}|preset:[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

/** A reference from an address or a pin, or null when it can't be one. */
export function readPresetRef(value: string | null | undefined): PresetRef | null {
  return value && REF.test(value) ? value : null;
}

/** Where a preset is shown: search results, pins and applied templates link here. */
export function presetHref(ref: PresetRef): string {
  return `${VIZ_HOME}?preset=${encodeURIComponent(ref)}`;
}
