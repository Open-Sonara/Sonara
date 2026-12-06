/**
 * Sonara Migration (Phase 38), MI: the wizard's matching policy (how recordings are identified: exact identifiers
 * first, what goes to review, whether reference-only recordings are kept for what has no file; `plan.matching`) and
 * metadata conflict policy (`plan.metadata_policy`). Owned by MI; set `available` to true once it works.
 */
import type { MigrationPart, PlanPartProps } from "./types";

function MatchingPart(): null {
  return null;
}

/** Wizard step `matching`: identity and metadata policies. */
export const Matching: MigrationPart<PlanPartProps> = { available: false, owner: "MI", heading: "Matching", Component: MatchingPart };
