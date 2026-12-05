/**
 * Sonara Watch (Phase 37), WP: the default monitoring profile and how its keys combine (profile, follow, target and collection overrides; `GET /collection-profiles/effective`), acquisition defaults (opt-in), and the person's Watch data (export, delete). Owned by WP; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function AutomationPart(): null {
  return null;
}

export const Automation: WatchSettingsPart = { available: false, heading: "Profiles and automation", Component: AutomationPart };
