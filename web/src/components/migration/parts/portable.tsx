/**
 * Sonara Migration (Phase 38), MP: the Sonara bundle upload for the wizard's source step, the rollback preview
 * (`/migration/jobs/{id}/rollback-preview`), the report view (JSON and CSV downloads, diagnostic export), the
 * cutover checklist and the synchronization settings of a plan. The exports page is MP's own (`/migration/exports`,
 * listed through `lib/migration/built/portable.ts`). Owned by MP; set `available` to true once each part works.
 */
import type { JobPartProps, MigrationPart, PlanPartProps, UploadPartProps } from "./types";

function BundleUploadPart(): null {
  return null;
}

function RollbackPart(): null {
  return null;
}

function ReportPart(): null {
  return null;
}

function CutoverPart(): null {
  return null;
}

function SyncPart(): null {
  return null;
}

/** Wizard step `source`: upload a Sonara migration bundle. */
export const BundleUpload: MigrationPart<UploadPartProps> = { available: false, owner: "MP", heading: "Sonara bundle", Component: BundleUploadPart };

/** Job page and Rollback page: what rolling back would revert or keep. */
export const Rollback: MigrationPart<JobPartProps> = { available: false, owner: "MP", heading: "Roll back", Component: RollbackPart };

/** Job page and Reports page: the durable report with downloads. */
export const Report: MigrationPart<JobPartProps> = { available: false, owner: "MP", heading: "Report", Component: ReportPart };

/** Plan page and Synchronization page: the cutover checklist. */
export const Cutover: MigrationPart<PlanPartProps> = { available: false, owner: "MP", heading: "Cutover", Component: CutoverPart };

/** Plan page and Synchronization page: manual or scheduled incremental sync. */
export const Sync: MigrationPart<PlanPartProps> = { available: false, owner: "MP", heading: "Synchronization", Component: SyncPart };
