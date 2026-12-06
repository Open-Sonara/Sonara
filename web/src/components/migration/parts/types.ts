/**
 * Sonara Migration (Phase 38): the composition slots MX's pages offer the other builders. Each part lives in its
 * builder's own file under `parts/` (`adopt.tsx` MA, `identity.tsx` MI, `library.tsx` ML, `history.tsx` MH,
 * `automation.tsx` MC, `portable.tsx` MP); `parts/index.ts` lists them in order and MX's pages render the available
 * ones. A part whose `available` is false is left out entirely (no placeholder), and so is one needing a permission
 * the person lacks. Builders change only their own file; a new slot goes through contracts.md and MX.
 */
import type { ComponentType } from "react";
import type { Permission } from "@/lib/api/types";
import type { MigrationOwner } from "@/lib/migration/nav";
import type { JobView, MigrationCategory, PlanView, SourceView, UploadView } from "@/lib/migration/types";

/** A wizard step's or a page's panel about a source (its libraries, users, path mappings…). */
export interface SourcePartProps {
  source: SourceView;
  /** Whether the person has `migration.manage`. */
  canManage: boolean;
}

/** A wizard step's or a page's panel about a plan (its options, sync, cutover…). Changes go through the plan API. */
export interface PlanPartProps {
  plan: PlanView;
  /** The plan's source (null when it was removed). */
  source: SourceView | null;
  canManage: boolean;
  /** Read-only, e.g. while a job of the plan is in progress. */
  disabled?: boolean;
  /** Called after the part saved a change to the plan (MX refreshes the plan and its preview state). */
  onSaved?: (plan: PlanView) => void;
}

/** A category's options in the wizard's categories and matching steps (kept in `plan.categories[category].options`). */
export interface CategoryOptionsProps {
  category: MigrationCategory;
  value: Record<string, unknown>;
  /** The whole options object for the category (MX saves it with the plan). */
  onChange: (options: Record<string, unknown>) => void;
  plan: PlanView;
  source: SourceView | null;
  canManage: boolean;
  disabled?: boolean;
}

/** A panel on a job's page (follow-up automation, rollback, report…). */
export interface JobPartProps {
  job: JobView;
  canManage: boolean;
}

/** An upload control in the wizard's source step (e.g. a Sonara bundle). */
export interface UploadPartProps {
  onUploaded: (upload: UploadView) => void;
  disabled?: boolean;
  /** The source type being connected (upload parts apply to their own type only, through `appliesTo`). */
  adapter?: string;
}

export interface MigrationPart<P> {
  /** False until the part's builder ships it: MX's page then leaves it out entirely (no placeholder). */
  available: boolean;
  owner: MigrationOwner;
  /** The part's heading where it's shown. */
  heading: string;
  /** Shown only to people with this permission (besides `migration.use`). */
  permission?: Permission;
  /** Shown only where this holds (e.g. a job part about audio files on jobs that have a media stage). */
  appliesTo?: (props: P) => boolean;
  Component: ComponentType<P>;
}

export interface CategoryOptionsPart extends MigrationPart<CategoryOptionsProps> {
  /** The categories whose options this part edits (one part per category at most). */
  categories: readonly MigrationCategory[];
}
