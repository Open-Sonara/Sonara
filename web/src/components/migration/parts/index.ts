/**
 * Sonara Migration (Phase 38): every composition slot, in the order MX's pages show them. MX owns this file (order and
 * placement); each part is its builder's own file. Pages call the `available*` helpers, which leave out parts not built
 * yet and parts needing a permission the person lacks: no placeholders.
 */
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import type { MigrationCategory } from "@/lib/migration/types";
import { MediaModes, MediaResult, PathMappings } from "./adopt";
import { Followup, MonitoringOptions, MonitoringReview, Template } from "./automation";
import { HistoryOptions } from "./history";
import { Matching } from "./identity";
import { LibraryOptions, SmartCompatibility } from "./library";
import { BundleUpload, Cutover, Report, Rollback, Sync } from "./portable";
import type { CategoryOptionsPart, JobPartProps, MigrationPart, PlanPartProps, SourcePartProps, UploadPartProps } from "./types";
import { VaultComparisonView } from "./vault";

/** Source page and the wizard's `libraries` step. */
export const SOURCE_PARTS: readonly MigrationPart<SourcePartProps>[] = [PathMappings];
/** The wizard's `libraries` and `matching` steps and the plan page, in this order. */
export const PLAN_PARTS: readonly MigrationPart<PlanPartProps>[] = [Template, MediaModes, Matching, Sync, Cutover];
/** Options per category (wizard `categories` and `matching` steps). */
export const CATEGORY_OPTION_PARTS: readonly CategoryOptionsPart[] = [LibraryOptions, HistoryOptions, MonitoringOptions];
/** The job page, in this order (Phase 40 adds Sonara Vault's comparison before the rollback). */
export const JOB_PARTS: readonly MigrationPart<JobPartProps>[] = [Report, MediaResult, Followup, MonitoringReview, SmartCompatibility, VaultComparisonView, Rollback];
/** The wizard's connection step for upload sources: each in place of the plain export upload, for its own source type. */
export const UPLOAD_PARTS: readonly MigrationPart<UploadPartProps>[] = [{ ...BundleUpload, appliesTo: ({ adapter }) => adapter === "sonara_bundle" }];

type Person = Pick<User, "permissions"> | null | undefined;

/** The parts that work and that the person may see. */
export function availableParts<P>(parts: readonly MigrationPart<P>[], user: Person): MigrationPart<P>[] {
  return parts.filter((p) => p.available && (!p.permission || hasPermission(user, p.permission)));
}

/** The options part for a category, if one is available to the person. */
export function categoryOptionsPart(category: MigrationCategory, user: Person, parts: readonly CategoryOptionsPart[] = CATEGORY_OPTION_PARTS): CategoryOptionsPart | null {
  return parts.find((p) => p.available && p.categories.includes(category) && (!p.permission || hasPermission(user, p.permission))) ?? null;
}
