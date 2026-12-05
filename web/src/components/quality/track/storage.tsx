/**
 * Sonara Quality (Phase 36), QS: the storage locations of each asset and the remote playback variants. Owned by QS; set `available` to true once it works.
 */
import type { QualityPart } from "./types";

function StoragePart(): null {
  return null;
}

export const Storage: QualityPart = { available: false, heading: "Storage and playback", Component: StoragePart };
