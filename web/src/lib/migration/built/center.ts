/**
 * Sonara Migration (Phase 38): the Migration center pages MX has built. MX owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: overview, new, jobs, plans, sources, reviews, sync, history,
 * reports, rollback, settings); until then the page isn't listed.
 */
import type { MigrationPageKey } from "../nav";

export const BUILT: readonly MigrationPageKey[] = [];
