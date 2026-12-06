/**
 * Sonara Migration (Phase 38), MA: the wizard's library and storage step (media mode per library: zero-copy adoption,
 * read-only, copy, move, metadata only, reference only, cloud; hints say plainly what each mode does to files) and the
 * source's path mappings with validation results and suggestions (`/migration/sources/{id}/path-mappings` and
 * `…/validate`). Owned by MA; set `available` to true once each part works.
 */
import type { MigrationPart, PlanPartProps, SourcePartProps } from "./types";

function MediaModesPart(): null {
  return null;
}

function PathMappingsPart(): null {
  return null;
}

/** Wizard step `libraries`: media mode per library (administrators). */
export const MediaModes: MigrationPart<PlanPartProps> = { available: false, owner: "MA", heading: "Music files", permission: "migration.manage", Component: MediaModesPart };

/** Source page and wizard step `libraries`: where the source's paths are in Sonara (administrators). */
export const PathMappings: MigrationPart<SourcePartProps> = { available: false, owner: "MA", heading: "Path mappings", permission: "migration.manage", Component: PathMappingsPart };
