/**
 * Sonara Migration (Phase 38): the Migration center's sections (§54.41), in the spec's order, and who builds each. A
 * section is listed only once its page works: its owner adds the key to their own `built/<area>.ts` (never this file),
 * so nothing unbuilt is ever shown.
 *
 *   Overview                     /migration           MX  built/center.ts
 *   New migration                /migration/new       MX                    (the wizard; other builders' option components)
 *   Active jobs                  /migration/jobs      MX                    (job detail /migration/jobs/[id])
 *   Saved configurations         /migration/plans     MX                    (plans; detail /migration/plans/[id])
 *   Connected sources            /migration/sources   MX                    (detail /migration/sources/[id])
 *   Review queue                 /migration/reviews   MX
 *   Incremental synchronization  /migration/sync      MX                    (composes MP's sync and cutover components)
 *   Migration history            /migration/history   MX
 *   Reports                      /migration/reports   MX                    (composes MP's report view)
 *   Exports                      /migration/exports   MP  built/portable.ts (exports and Sonara bundles)
 *   Rollback                     /migration/rollback  MX                    (composes MP's rollback preview)
 *   Settings                     /migration/settings  MX                    (the `migration` settings group; migration.manage)
 *
 * The other builders (MA, MI, ML, MH, MS, MC) add components to MX's pages through the composition slots in
 * `components/migration/parts/*` and own no section. Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as CENTER } from "./built/center";
import { BUILT as PORTABLE } from "./built/portable";

export type MigrationPageKey = "overview" | "new" | "jobs" | "plans" | "sources" | "reviews" | "sync" | "history" | "reports" | "exports" | "rollback" | "settings";

/** The Phase 38 builders: MA adoption, MI identity, ML library data, MH history, MS servers, MC automation and monitoring, MP portability, MX the center. */
export type MigrationOwner = "MA" | "MI" | "ML" | "MH" | "MS" | "MC" | "MP" | "MX";

export interface MigrationSection {
  key: MigrationPageKey;
  href: string;
  label: string;
  owner: MigrationOwner;
  /** Shown only to people with this permission (`migration.use` is checked for the whole center). */
  permission?: Permission;
}

export const MIGRATION_SECTIONS: readonly MigrationSection[] = [
  { key: "overview", href: "/migration", label: "Overview", owner: "MX" },
  { key: "new", href: "/migration/new", label: "New migration", owner: "MX" },
  { key: "jobs", href: "/migration/jobs", label: "Active jobs", owner: "MX" },
  { key: "plans", href: "/migration/plans", label: "Saved configurations", owner: "MX" },
  { key: "sources", href: "/migration/sources", label: "Connected sources", owner: "MX" },
  { key: "reviews", href: "/migration/reviews", label: "Review queue", owner: "MX" },
  { key: "sync", href: "/migration/sync", label: "Incremental synchronization", owner: "MX" },
  { key: "history", href: "/migration/history", label: "Migration history", owner: "MX" },
  { key: "reports", href: "/migration/reports", label: "Reports", owner: "MX" },
  { key: "exports", href: "/migration/exports", label: "Exports", owner: "MP" },
  { key: "rollback", href: "/migration/rollback", label: "Rollback", owner: "MX" },
  { key: "settings", href: "/migration/settings", label: "Settings", owner: "MX", permission: "migration.manage" },
];

/** The pages that work on this build (each area's `built/<area>.ts`). */
export const BUILT_PAGES: ReadonlySet<MigrationPageKey> = new Set([...CENTER, ...PORTABLE]);

/** Whether someone may open the Migration center at all (`migration.use`). */
export function canUseMigration(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "migration.use");
}

/** The sections to list for a person: built pages they may open, in the spec's order. */
export function visibleMigrationSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<MigrationPageKey> = BUILT_PAGES): MigrationSection[] {
  if (!canUseMigration(user)) return [];
  return MIGRATION_SECTIONS.filter((s) => built.has(s.key) && (!s.permission || hasPermission(user, s.permission)));
}

/** Whether the administrators' Settings link to `/migration/settings` should be listed (only once that page works). */
export function migrationSettingsAvailable(built: ReadonlySet<MigrationPageKey> = BUILT_PAGES): boolean {
  return built.has("settings");
}

/** Which section a path belongs to (the longest matching href; the overview is `/migration` exactly). */
export function activeMigrationSection(pathname: string, sections: readonly MigrationSection[]): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === "/migration") return sections.some((s) => s.href === "/migration") ? "/migration" : null;
  const match = sections
    .filter((s) => s.href !== "/migration" && (path === s.href || path.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}
