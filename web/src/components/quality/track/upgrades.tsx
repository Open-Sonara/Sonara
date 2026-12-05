/**
 * Sonara Quality (Phase 36), QU: alternatives and upgrade candidates (claimed qualities labelled claimed), mastering information and upgrade monitoring status; actions Search for upgrade, Reject candidate, Enable/Disable monitoring and Pin mastering. Owned by QU; set `available` to true once it works.
 */
import type { QualityPart } from "./types";

function UpgradesPart(): null {
  return null;
}

export const Upgrades: QualityPart = { available: false, heading: "Upgrades", Component: UpgradesPart };
