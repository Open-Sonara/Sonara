/**
 * Sonara Insights (Phase 43): periods of things that are asked again and again (reports, playlists, dashboards).
 * Not desktop-synced; no `next/*` imports.
 */
import type { Period } from "../types";

/** Whether a period is another one later ("last week"), rather than days that stay ("2015", two dates). */
export function moving(period: Period): boolean {
  return "preset" in period && period.preset !== "lifetime";
}
