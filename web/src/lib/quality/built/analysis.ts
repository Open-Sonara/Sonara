/**
 * Sonara Quality (Phase 36): the Quality center pages QA has built. QA owns this file and adds a page's key
 * here once the page works (its entries in `../nav.ts`: audio-health, suspected-transcodes, corrupted, analysis-queue); until then the page isn't listed.
 */
import type { QualityPageKey } from "../nav";

export const BUILT: readonly QualityPageKey[] = ["audio-health", "suspected-transcodes", "corrupted", "analysis-queue"];
