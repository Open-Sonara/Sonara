/**
 * Sonara Watch (Phase 37), WN: which Watch events notify the person (release announced, date changed, delayed, cancelled, release day, available, reminders, discoveries, collaborations, music videos, playlist changes, monitoring problems), reminder offsets, quiet hours, the digest, and private calendar feeds (create, copy the link once, revoke). Owned by WN; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function NotificationsPart(): null {
  return null;
}

export const Notifications: WatchSettingsPart = { available: false, heading: "Notifications and reminders", Component: NotificationsPart };
