/**
 * Sonara Migration (Phase 38), MC: the follow-up automation preview and approval (`/migration/jobs/{id}/followup`),
 * "Review imported monitoring" with usage estimates, options for collections, monitoring and quality profiles, and
 * applying a migration plan template to a draft (`/migration/plans/{id}/template`). Owned by MC; set `available` to
 * true once each part works.
 */
import type { CategoryOptionsPart, JobPartProps, MigrationPart, PlanPartProps } from "./types";

function FollowupPart(): null {
  return null;
}

function MonitoringReviewPart(): null {
  return null;
}

function MonitoringOptionsPart(): null {
  return null;
}

function TemplatePart(): null {
  return null;
}

/** Job page: automation held back during the migration, previewed and approved explicitly. */
export const Followup: MigrationPart<JobPartProps> = { available: false, owner: "MC", heading: "Follow-up automation", Component: FollowupPart };

/** Job page: imported monitoring stays paused until reviewed, with request usage estimates. */
export const MonitoringReview: MigrationPart<JobPartProps> = { available: false, owner: "MC", heading: "Imported monitoring", Component: MonitoringReviewPart };

/** Wizard steps `categories`/`matching`: collections, monitoring, quality profile and automation options. */
export const MonitoringOptions: CategoryOptionsPart = {
  available: false,
  owner: "MC",
  heading: "Monitoring and automation",
  categories: ["collections", "monitoring", "quality_profiles", "automation"],
  Component: MonitoringOptionsPart,
};

/** Plan page and wizard: start from a migration plan template. */
export const Template: MigrationPart<PlanPartProps> = { available: false, owner: "MC", heading: "Start from a template", Component: TemplatePart };
