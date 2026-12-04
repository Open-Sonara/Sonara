/** Sonara Collections (Phase 35): what each kind of collection job is called in the app. */
import type { CollectionJobKind } from "./types";

export const JOB_LABELS: Record<CollectionJobKind, string> = {
  scan: "Checking recordings",
  refresh: "Refreshing the catalog",
  preview: "Estimating completion",
  complete: "Requesting recordings",
  replicate: "Copying to cloud storage",
  report: "Collection report",
  import: "Importing",
  export: "Exporting",
  cleanup_preview: "Cleanup preview",
  cleanup: "Cleanup",
  reconcile: "Matching new recordings",
};
