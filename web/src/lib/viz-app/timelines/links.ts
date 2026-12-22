/**
 * Sonara Visualizer (Phase 44): addresses of the timeline pages, for links from elsewhere (a song's menu, the player).
 * Tiny on purpose: nothing of the editor or the engine comes with it.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { vizBuilt } from "../nav";

export const TIMELINES_HREF = "/visualizer/timelines";
export const NEW_TIMELINE = `${TIMELINES_HREF}/new`;

export const timelineHref = (id: string) => `${TIMELINES_HREF}/${encodeURIComponent(id)}`;
/** "Make a timeline" for a song: it shows the song's timelines first, and makes a new one with one click. */
export const newTimelineHref = (trackId: string) => `${NEW_TIMELINE}?track=${encodeURIComponent(trackId)}`;

const NEEDS: readonly Permission[] = ["library.stream", "visualizer.use"];

/** Whether to offer "Visualizer timeline…" for a song. */
export function canMakeTimelines(user: Pick<User, "permissions"> | null | undefined): boolean {
  return vizBuilt("timelines") && NEEDS.every((p) => hasPermission(user, p));
}
