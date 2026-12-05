/**
 * Sonara Quality (Phase 36), QL: the current preferred asset, previous assets and backup availability, and an upgrade in progress; actions Change preferred asset and Restore previous asset. Owned by QL; set `available` to true once it works.
 */
import type { QualityPart } from "./types";

function AssetsPart(): null {
  return null;
}

export const Assets: QualityPart = { available: false, heading: "Assets and backups", Component: AssetsPart };
