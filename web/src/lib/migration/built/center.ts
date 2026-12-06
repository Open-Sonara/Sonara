/**
 * Sonara Migration (Phase 38): the Migration center pages MX has built. MX owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: overview, new, jobs, plans, sources, reviews, sync, history,
 * reports, rollback, settings); until then the page isn't listed.
 *
 * Synchronization, Reports and Rollback compose MP's parts (`components/migration/parts/portable.tsx`): each is listed
 * only while the part it shows works, so none of them is ever an empty page.
 */
import { Cutover, Report, Rollback, Sync } from "@/components/migration/parts/portable";
import type { MigrationPageKey } from "../nav";

/** The pages that need another builder's part, and whether it works on this build. */
export function composedPages(parts: { sync: boolean; report: boolean; rollback: boolean }): MigrationPageKey[] {
  return [...(parts.sync ? (["sync"] as const) : []), ...(parts.report ? (["reports"] as const) : []), ...(parts.rollback ? (["rollback"] as const) : [])];
}

export const BUILT: readonly MigrationPageKey[] = [
  "overview",
  "new",
  "jobs",
  "plans",
  "sources",
  "reviews",
  "history",
  "settings",
  ...composedPages({ sync: Sync.available || Cutover.available, report: Report.available, rollback: Rollback.available }),
];
