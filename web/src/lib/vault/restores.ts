/**
 * Sonara Vault (Phase 40), W2: the Restore Center (`/vault/restores`): previews, conflict policies and decisions,
 * runs, results, cancel and undo (API.md, Vault, "Restores and the explorer"; server `services/vault/restores.py`
 * and `restore_apply.py`). The queries sit under `vaultKeys.restores`, so `vault.restore` and `vault.job` events
 * refresh them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";

const enc = encodeURIComponent;

// --- conflict policies and decisions -------------------------------------------------------------------------------

export const CONFLICT_POLICIES = ["missing_only", "keep_current", "merge", "use_backup", "copy", "ask"] as const;
export type ConflictPolicy = (typeof CONFLICT_POLICIES)[number];
export const DECISIONS = ["missing_only", "keep_current", "merge", "use_backup", "copy", "skip"] as const;
export type Decision = (typeof DECISIONS)[number];

export const POLICY_TEXT: Record<ConflictPolicy, { label: string; description: string }> = {
  missing_only: {
    label: "Only what’s missing",
    description: "What exists now is left alone; only what’s gone comes back.",
  },
  keep_current: {
    label: "Keep what’s there, add what’s missing",
    description: "Every current value stays. Rows only the backup has are added: a playlist’s removed entries come back at its end, deleted ratings return.",
  },
  merge: {
    label: "Fill in empty values",
    description: "Like keeping what’s there, and empty current values are filled from the backup (never ids, links, dates or states).",
  },
  use_backup: {
    label: "Use the backup’s version",
    description: "What exists is replaced with the backup’s version under the same ids. Current audio files stay.",
  },
  copy: {
    label: "Restore as copies",
    description: "The backup’s version comes back beside what exists, under new ids.",
  },
  ask: {
    label: "Let me decide for each",
    description: "The preview lists every conflict and you choose what happens to each before starting.",
  },
};

export const DECISION_LABELS: Record<Decision, string> = {
  missing_only: "Leave it as it is",
  keep_current: "Keep it, add what’s missing",
  merge: "Fill in empty values",
  use_backup: "Use the backup’s version",
  copy: "Restore as a copy",
  skip: "Skip it",
};

/** What can be decided about one thing. A Blend (Phase 42) isn't copied: its participants agreed to that one only. */
export function decisionsFor(type: string): readonly Decision[] {
  return type === "blend" ? DECISIONS.filter((d) => d !== "copy") : DECISIONS;
}

// --- shapes ----------------------------------------------------------------------------------------------------

export const RESTORE_STATES = ["preview", "ready", "running", "completed", "partial", "failed", "cancelled", "expired"] as const;
export type RestoreState = (typeof RESTORE_STATES)[number];

export interface SelectionItem {
  type: string;
  id: string;
}

export interface RestoreSelection {
  items: SelectionItem[];
  options?: { include_tracks?: boolean } & Record<string, unknown>;
}

export interface PlanMedia {
  files?: number;
  available?: number;
  bytes?: number;
  /** Why files can't be restored, with how many: `not_in_point`, `not_stored`, `not_stored:<state>`, `object_<state>`. */
  unavailable?: Record<string, number>;
  /** The server's link for finding the recordings elsewhere (its value isn't a website route). */
  reconcile?: string;
}

export interface PlanDependency {
  type: string;
  id?: string;
  label?: string | null;
  /** `matched` (a current one is used), `restored` (it comes back too), `missing` (a playlist's recordings). */
  status: string;
  live_id?: string;
  count?: number;
  ids?: string[];
}

export type PlanStatus = "missing" | "exists" | "matches" | "not_in_point" | "forbidden" | "owner_gone" | "unsupported";
export type PlanAction = "restore" | "skip" | "add_missing_rows" | "merge" | "replace" | "copy" | "ask" | "none";

export interface PlanItem {
  key: string;
  type: string;
  id: string;
  label?: string;
  owner_id?: string;
  status: PlanStatus | string;
  live_id?: string;
  match?: { method?: string; state?: string; confidence?: number };
  action?: PlanAction | string;
  rows?: Record<string, number>;
  dependencies?: PlanDependency[];
  media?: PlanMedia;
  reason?: string;
}

export interface PreviewReady {
  state: "ready";
  point: { id: UUID; kind: string; created_at: string; status: string };
  staging: { needed: boolean; available?: boolean; reason?: string; message?: string; database?: string };
  items: PlanItem[];
  conflicts: string[];
  needs_decisions: boolean;
  unsupported: PlanItem[];
  totals: { entities: number; restorable: number; rows: number; media_files: number; media_bytes: number };
}

export type RestorePreview = { state: "preparing" } | PreviewReady | { state: "failed"; error: string; reason?: string | null };

export type EntityOutcome = "restored" | "added_missing" | "merged" | "replaced" | "copied" | "kept_current" | "skipped" | "not_restored" | "failed";
export type MediaOutcome = "restored" | "already_present" | "not_written" | "unavailable" | "failed";

export interface EntityResult {
  outcome: EntityOutcome | string;
  live_id?: string;
  inserted?: number;
  reason?: string;
  status?: string;
  media?: { audio_file_id: string; outcome: MediaOutcome | string; reason?: string; reconcile?: string }[];
  media_counts?: Record<string, number>;
}

export interface RestoreResults {
  entities?: Record<string, EntityResult>;
  reapplied?: { records?: number; reinserted?: number; applied?: number; rows?: number; skipped?: number };
  staging?: { available: boolean; message?: string };
  error?: string;
  undone_at?: string;
  undo?: { entity_type: string; entity_id?: string; inserted?: number; relinked?: number }[];
}

export interface RestoreEstimate {
  estimate: boolean;
  media_bytes: number;
  database_bytes: number;
  download_bytes: number;
  cost: number | null;
  note?: string;
}

export interface Restore {
  id: UUID;
  kind: string;
  state: RestoreState | string;
  point_id: UUID | null;
  source: string;
  selection: RestoreSelection | null;
  conflict_policy: ConflictPolicy;
  decisions: Record<string, Decision> | null;
  target: { library_root_id?: string } | null;
  preview: RestorePreview | null;
  results: RestoreResults | null;
  estimate: RestoreEstimate | null;
  requested_by_id: UUID | null;
  job_id: UUID | null;
  job_status: string | null;
  job_step: string | null;
  created_at: string;
  expires_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_s: number | null;
}

export interface RestorePage {
  items: Restore[];
  next_cursor: string | null;
}

export interface PreviewRequest {
  point_id: UUID;
  selection: RestoreSelection;
  conflict_policy?: ConflictPolicy;
  target?: { library_root_id: UUID } | null;
}

// --- client ----------------------------------------------------------------------------------------------------

export const restoresApi = {
  list: (state: string | null, cursor?: string | null) => api.get<RestorePage>("/vault/restores", { query: { state: state ?? undefined, cursor: cursor ?? undefined, limit: 30 } }),
  get: (id: UUID) => api.get<Restore>(`/vault/restores/${enc(id)}`),
  preview: (body: PreviewRequest) => api.post<Restore>("/vault/restores/preview", { ...body, source: "point", target: body.target ?? undefined }),
  start: (id: UUID, decisions: Record<string, Decision>, options?: { waitForProtection?: boolean }) =>
    api.post<{ job: { id: UUID; status: string }; restore: Restore }>("/vault/restores", { restore_id: id, decisions }, options),
  cancel: (id: UUID) => api.post<Restore>(`/vault/restores/${enc(id)}/cancel`),
  undo: (id: UUID, options?: { waitForProtection?: boolean }) => api.post<{ job: { id: UUID; status: string } }>(`/vault/restores/${enc(id)}/undo`, undefined, options),
};

export const restoreKeys = {
  list: (state: string | null) => [...vaultKeys.restores, "list", state] as const,
  one: (id: UUID) => vaultKeys.restore(id),
};

// --- logic -----------------------------------------------------------------------------------------------------

export const STATE_LABELS: Record<string, string> = {
  preview: "Preview",
  ready: "Starting",
  running: "Restoring",
  completed: "Finished",
  partial: "Partly finished",
  failed: "Failed",
  cancelled: "Cancelled",
  expired: "Preview expired",
};

export const STATE_FILTER_LABELS: Record<string, string> = {
  any: "Any state",
  preview: "Previews",
  ready: "Starting",
  running: "Restoring",
  completed: "Finished",
  partial: "Partly finished",
  failed: "Failed",
  cancelled: "Cancelled",
  expired: "Expired previews",
};

export const STATE_FILTERS = ["any", ...RESTORE_STATES] as const;

/** A restore's state in words; a preview says whether it's being prepared, ready to start or failed. */
export function restoreStateLabel(restore: Pick<Restore, "state" | "preview">): string {
  if (restore.state === "preview") {
    const preview = restore.preview?.state ?? "preparing";
    if (preview === "ready") return "Ready to start";
    if (preview === "failed") return "Preview failed";
    return "Preparing the preview";
  }
  return STATE_LABELS[restore.state] ?? restore.state;
}

/**
 * Is the restore still moving (a preview being prepared, a run queued or running)? Such pages refresh until it
 * settles. `ready` is a started restore whose job hasn't begun yet.
 */
export function inProgress(restore: Pick<Restore, "state" | "preview">): boolean {
  return restore.state === "running" || restore.state === "ready" || (restore.state === "preview" && (restore.preview?.state ?? "preparing") === "preparing");
}

/** Can it be started (a ready preview not yet started)? */
export function startable(restore: Pick<Restore, "state" | "preview">): boolean {
  return restore.state === "preview" && restore.preview?.state === "ready";
}

/** Can it be cancelled (a preview being prepared, or a run)? A ready preview simply expires. */
export function cancellable(restore: Pick<Restore, "state" | "preview">): boolean {
  return inProgress(restore);
}

export function isFinished(state: string): boolean {
  return state === "completed" || state === "partial" || state === "failed" || state === "cancelled";
}

export function previewReady(restore: Pick<Restore, "preview">): PreviewReady | null {
  return restore.preview && restore.preview.state === "ready" ? (restore.preview as PreviewReady) : null;
}

export const TYPE_LABELS: Record<string, string> = {
  recording: "Recording",
  album: "Album",
  artist: "Artist",
  playlist: "Playlist",
  playlist_folder: "Playlist folder",
  collection: "Collection",
  quality_profile: "Quality profile",
  collection_profile: "Collection profile",
  workflow: "Workflow",
  blend: "Blend",
  insights_dashboard: "Dashboard",
  insights_report: "Report",
  visualizer_preset: "Visualizer preset",
  visualizer_collection: "Visualizer collection",
  settings: "Settings",
  audio_file: "Audio file",
  music_video: "Music video",
  user_preferences: "Personal preferences",
  metadata: "Metadata",
};

export function typeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type;
}

export const PLAN_STATUS_LABELS: Record<string, string> = {
  missing: "Missing now",
  exists: "Exists now",
  matches: "Matches a current one",
  not_in_point: "Not in this point",
  forbidden: "Not yours",
  owner_gone: "Owner gone",
  unsupported: "Can’t be restored",
};

const ACTION_TEXT: Record<string, string> = {
  restore: "Comes back",
  skip: "Left as it is",
  add_missing_rows: "Kept; what’s missing is added",
  merge: "Kept; empty values filled in",
  replace: "Replaced with the backup’s version",
  copy: "Restored as a copy",
  ask: "You decide",
  none: "Nothing happens",
};

export function actionText(action: string | undefined): string {
  return action ? (ACTION_TEXT[action] ?? action) : "";
}

const MATCH_METHODS: Record<string, string> = {
  checksum: "the same audio (checksum)",
  path: "the same file path",
  mbid: "the same MusicBrainz id",
  isrc: "the same ISRC",
  metadata: "the same title, artists and album",
  mapping: "an earlier match",
};

/** "Matches a current recording by the same ISRC". */
export function matchText(item: Pick<PlanItem, "type" | "match">): string | null {
  if (!item.match) return null;
  const how = item.match.method ? (MATCH_METHODS[item.match.method] ?? item.match.method) : null;
  return how ? `It matches a current ${typeLabel(item.type).toLowerCase()} by ${how}.` : `It matches a current ${typeLabel(item.type).toLowerCase()}.`;
}

/** Why files can't be restored, in words. */
export function unavailableText(reason: string): string {
  if (reason === "not_in_point") return "not in this recovery point";
  if (reason === "not_stored") return "not stored with the point";
  if (reason.startsWith("not_stored:")) return `not stored with the point (${reason.slice("not_stored:".length).replace(/_/g, " ")})`;
  if (reason.startsWith("object_")) return `its stored copy is ${reason.slice("object_".length).replace(/_/g, " ")}`;
  if (reason === "no_root") return "its library is gone";
  if (reason === "read_only_root") return "its library is read-only or turned off";
  return reason.replace(/_/g, " ");
}

/**
 * The website's page for missing recordings (Collections → Missing), where files a restore couldn't bring back are
 * reconciled; the server's `reconcile` value names the same page.
 */
export const RECONCILE_HREF = "/collections/missing";

export const OUTCOME_LABELS: Record<string, string> = {
  restored: "Restored",
  added_missing: "Missing parts added",
  merged: "Empty values filled in",
  replaced: "Replaced with the backup’s version",
  copied: "Restored as a copy",
  kept_current: "Kept as it was",
  skipped: "Skipped",
  not_restored: "Not restored",
  failed: "Failed",
};

export const MEDIA_OUTCOME_LABELS: Record<string, string> = {
  restored: "Restored",
  already_present: "Already there",
  not_written: "Not written",
  unavailable: "Unavailable",
  failed: "Failed",
};

const OUTCOME_REASONS: Record<string, string> = {
  forbidden: "You can’t restore it.",
  not_in_point: "It isn’t in this recovery point.",
  unsupported: "It can’t be restored from a recovery point.",
};

export function outcomeReason(result: EntityResult): string | null {
  if (!result.reason) return null;
  return OUTCOME_REASONS[result.reason] ?? result.reason;
}

export function outcomeTone(outcome: string): "good" | "warning" | "bad" | "neutral" {
  if (outcome === "failed") return "bad";
  if (outcome === "not_restored") return "warning";
  if (outcome === "skipped" || outcome === "kept_current") return "neutral";
  return "good";
}

export function stateTone(restore: Pick<Restore, "state" | "preview">): "good" | "warning" | "bad" | "neutral" {
  const state = restore.state;
  if (state === "preview" && restore.preview?.state === "failed") return "bad";
  if (state === "completed") return "good";
  if (state === "partial" || state === "expired") return "warning";
  if (state === "failed") return "bad";
  return "neutral";
}

/** Counts of a run's outcomes as the server counts them (`restores._counts`). */
export function resultCounts(results: RestoreResults | null | undefined): { restored: number; skipped: number; failed: number } {
  let restored = 0;
  let skipped = 0;
  let failed = 0;
  for (const value of Object.values(results?.entities ?? {})) {
    if (value.outcome === "failed") failed += 1;
    else if (value.outcome === "skipped" || value.outcome === "kept_current" || value.outcome === "not_restored") skipped += 1;
    else restored += 1;
  }
  return { restored, skipped, failed };
}

/** The conflicts still without a decision when the policy is `ask`. */
export function undecided(preview: PreviewReady, decisions: Record<string, Decision | undefined>): string[] {
  if (!preview.needs_decisions) return [];
  return preview.conflicts.filter((key) => !decisions[key]);
}

/** Only decisions for keys that are conflicts (the server answers 400 for others). */
export function cleanDecisions(preview: PreviewReady, decisions: Record<string, Decision | undefined>): Record<string, Decision> {
  const out: Record<string, Decision> = {};
  for (const key of preview.conflicts) {
    const value = decisions[key];
    if (value) out[key] = value;
  }
  return out;
}

/** Does the selection bring back workflows (which come back turned off, waiting for review)? */
export function hasWorkflows(preview: PreviewReady): boolean {
  return preview.items.some((item) => item.type === "workflow" && item.status !== "unsupported" && item.action !== "none" && item.action !== "skip");
}

/** "Restoring": what the job is doing now, from its step. */
const STEP_TEXT: Record<string, string> = {
  index: "Reading the recovery point’s index",
  staging: "Opening the backup’s database",
  planning: "Working out what changes",
  starting: "Starting",
  restoring: "Restoring",
  reapplying: "Applying later deletions again",
};

export function stepText(step: string | null | undefined): string | null {
  return step ? (STEP_TEXT[step] ?? step.replace(/_/g, " ")) : null;
}

/** What the restore selected, in words ("2 recordings, 1 playlist"). */
export function selectionText(selection: RestoreSelection | null | undefined): string {
  const counts = new Map<string, number>();
  for (const item of selection?.items ?? []) counts.set(item.type, (counts.get(item.type) ?? 0) + 1);
  if (counts.size === 0) return "Nothing selected";
  return [...counts.entries()]
    .map(([type, count]) => {
      const label = type === "settings" ? "settings group" : typeLabel(type).toLowerCase();
      return count === 1 ? `1 ${label}` : `${count.toLocaleString("en-US")} ${label}${label.endsWith("s") ? "" : "s"}`;
    })
    .join(", ");
}

/** Errors when starting, in words (409 reasons). */
export function startRefusal(reason: string | null): string | null {
  switch (reason) {
    case "expired":
      return "This preview has expired (previews last an hour). Preview the restore again.";
    case "already_started":
      return "This restore has already been started.";
    case "preview_not_ready":
      return "The preview isn’t ready yet.";
    default:
      return null;
  }
}

export function undoRefusal(reason: string | null): string | null {
  switch (reason) {
    case "not_finished":
      return "Only a finished restore can be undone.";
    case "already_undone":
      return "This restore has already been undone.";
    case "nothing_to_undo":
      return "This restore didn’t change anything that existed, so there is nothing to put back.";
    default:
      return null;
  }
}

/** Seconds as "12 s", "3 min 5 s", "1 h 4 min". */
export function durationText(seconds: number | null | undefined): string | null {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return null;
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}
