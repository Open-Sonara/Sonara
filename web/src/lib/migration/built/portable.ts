/**
 * Sonara Migration (Phase 38): the Migration center pages MP has built. MP owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: exports); until then the page isn't listed.
 */
import type { MigrationPageKey } from "../nav";

export const BUILT: readonly MigrationPageKey[] = ["exports"];
