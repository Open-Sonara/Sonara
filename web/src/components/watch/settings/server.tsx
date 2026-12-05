/**
 * Sonara Watch (Phase 37), WX: the server's Watch settings (the `watch` settings group, `acquisition.manage`; read-modify-write: `PUT /settings/watch` replaces the whole group): request budgets and provider caps, schedules, per-person caps, retention, automatic enrollment and acquisition switches, and provider usage. Owned by WX; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function ServerPart(): null {
  return null;
}

export const Server: WatchSettingsPart = { available: false, heading: "Server", serverOnly: true, Component: ServerPart };
