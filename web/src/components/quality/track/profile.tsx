/**
 * Sonara Quality (Phase 36), QP: the effective quality profile and where it comes from, the current and desired tier, compliance with reasons; actions Accept fallback permanently and Approve temporary fallback. Owned by QP; set `available` to true once it works.
 */
import type { QualityPart } from "./types";

function ProfilePart(): null {
  return null;
}

export const Profile: QualityPart = { available: false, heading: "Quality profile", Component: ProfilePart };
