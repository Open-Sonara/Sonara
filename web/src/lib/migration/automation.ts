/**
 * Sonara Migration (Phase 38), MC: the client of what follows a migration. The follow-up automation preview and its
 * approval (`/migration/jobs/{id}/followup`), "Review imported monitoring" (`/migration/jobs/{id}/monitoring`), quality
 * analysis of the imported audio (`/migration/jobs/{id}/quality-analysis`) and applying a plan preset to a draft
 * (`/migration/plans/{id}/template`), plus the pure helpers the parts in `components/migration/parts/automation.tsx`
 * render with. Query keys live under `migrationKeys.job(id)`, so the real-time handler's refresh reaches them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { JobState, JobView, PlanView } from "./types";

const enc = encodeURIComponent;

// --- types -----------------------------------------------------------------------------------------------------------

/** A workflow that would receive a job's deferred events, and what it can do. */
export interface FollowupWorkflow {
  id: UUID;
  name: string;
  scope: "personal" | "shared" | "system" | (string & {});
  owner_id: UUID | null;
  event_types: string[];
  events: number;
  /** Administrators approve any workflow; others only their own. */
  can_approve: boolean;
  acquires: boolean;
  replicates: boolean;
  monitors: boolean;
  notifies: boolean;
  destructive: boolean;
}

export interface FollowupEventType {
  event_type: string;
  label: string;
  pending: number;
  people: number;
}

/** Kinds of imported monitoring (`monitoring.imported_summary` / the activation preview's `items`). */
export const MONITORING_KINDS = ["artists", "releases", "collections", "targets", "subscriptions", "profiles"] as const;
export type MonitoringKind = (typeof MONITORING_KINDS)[number];
/** The kinds activation resumes (suggested monitoring profiles are reviewed in Collections instead). */
export const ACTIVATION_KINDS = ["artists", "releases", "targets", "subscriptions", "collections"] as const;
export type ActivationKind = (typeof ACTIVATION_KINDS)[number];

/** `GET /migration/jobs/{id}/followup`. */
export interface FollowupPreview {
  job_id: UUID;
  state: JobState;
  policy: "suppress" | "defer" | "allow_selected" | "allow_all" | (string & {});
  finished: boolean;
  reviewed_at: string | null;
  can_review: boolean;
  events: {
    stored: number;
    pending: number;
    replayed: number;
    /** Deferred past the per-job limit: counted only, not kept. */
    not_kept: number;
    deferred: Record<string, number>;
    suppressed: Record<string, number>;
  };
  event_types: FollowupEventType[];
  workflows: FollowupWorkflow[];
  monitoring: Partial<Record<MonitoringKind, number>>;
  replay_limit: number;
  max_deferred: number;
}

export interface FollowupSelection {
  /** The workflows that may receive the events (default: every listed one you may approve; `[]` runs nothing). */
  workflow_ids?: UUID[];
  event_types?: string[];
  /** Drop the events of the other types. */
  discard?: boolean;
}

/** `POST /migration/jobs/{id}/followup`. */
export interface FollowupResult {
  job_id: UUID;
  replayed: number;
  remaining: number;
  discarded: number;
  workflow_ids: UUID[];
  event_types: string[];
  followup_reviewed_at: string | null;
}

/** `GET /migration/jobs/{id}/monitoring`. */
export interface MonitoringPreview {
  job_id: UUID;
  can_activate: boolean;
  monitoring_enabled: boolean;
  unavailable_reason: string | null;
  items: Record<MonitoringKind, number>;
  requests: { first_checks: number; per_week: number; per_day: number; daily_budget: number; used_today: number; estimate: boolean };
  stagger: { window_hours: number; per_call: number; refresh_interval_hours: number };
  limits: { user_id: UUID; active: number; waiting: number; maximum: number; room: number; over_limit: number }[];
  acquisition: { automatic: boolean; acquiring: number; note: string };
  profiles: { id: UUID; name: string }[];
  monitored_artists: number;
}

/** `POST /migration/jobs/{id}/monitoring`. */
export interface ActivationResult {
  job_id: UUID;
  activated: Record<ActivationKind, number>;
  limited: number;
  failed: { kind: ActivationKind; id: UUID; reason: string }[];
  remaining: number;
  window_hours: number;
  first_check_at: string | null;
  last_check_at: string | null;
}

/** `POST /migration/jobs/{id}/quality-analysis` (202). */
export interface QualityAnalysisResult {
  job_id: UUID;
  requested: number;
  analysis: { requested?: number; files?: number; last_requested_at?: string; after?: string | null };
}

/** A migration plan preset (`.sonara-migration-plan.json`, a `migration_plan` template's content). */
export interface PlanPreset {
  format: "sonara-migration-plan";
  format_version: number;
  name: string;
  description?: string;
  version?: string;
  author?: string;
  min_sonara?: string;
  plan: Record<string, unknown>;
}

// --- client ----------------------------------------------------------------------------------------------------------

export const migrationAutomationKeys = {
  followup: (jobId: UUID) => ["migration", "jobs", "detail", jobId, "followup"] as const,
  monitoring: (jobId: UUID) => ["migration", "jobs", "detail", jobId, "monitoring"] as const,
};

export const migrationAutomationApi = {
  followup: (jobId: UUID) => api.get<FollowupPreview>(`/migration/jobs/${enc(jobId)}/followup`),
  /** Replays the chosen deferred events (at most `replay_limit` per call) and marks the follow-up reviewed. */
  approveFollowup: (jobId: UUID, selection: FollowupSelection) => api.post<FollowupResult>(`/migration/jobs/${enc(jobId)}/followup`, { selection }),
  monitoring: (jobId: UUID) => api.get<MonitoringPreview>(`/migration/jobs/${enc(jobId)}/monitoring`),
  /** Resumes the imported monitoring of these kinds (all by default), staggered; again while `remaining` > 0. */
  activateMonitoring: (jobId: UUID, kinds?: ActivationKind[]) => api.post<ActivationResult>(`/migration/jobs/${enc(jobId)}/monitoring`, kinds && kinds.length ? { kinds } : {}),
  /** 503 `ffmpeg_missing` without FFmpeg; 403 without `quality.use`. */
  qualityAnalysis: (jobId: UUID, batch?: number) => api.post<QualityAnalysisResult>(`/migration/jobs/${enc(jobId)}/quality-analysis`, batch ? { batch } : {}),
  /** Applies a preset to a draft plan (422 with field paths when it isn't one, or holds anything of one server). */
  applyTemplate: (planId: UUID, content: Record<string, unknown>, ref?: string) =>
    api.post<PlanView>(`/migration/plans/${enc(planId)}/template`, ref ? { content, ref } : { content }),
};

// --- helpers ---------------------------------------------------------------------------------------------------------

const FINISHED: readonly JobState[] = ["completed", "completed_with_errors", "failed", "cancelled"];

/** Whether a job has a follow-up at all (approved imports and syncs). */
export function hasFollowup(job: Pick<JobView, "kind" | "approved_at">): boolean {
  return (job.kind === "import" || job.kind === "sync") && job.approved_at !== null;
}

/** Whether the follow-up can be reviewed now and nobody has yet. */
export function followupDue(job: Pick<JobView, "kind" | "approved_at" | "state" | "followup_reviewed_at">): boolean {
  return hasFollowup(job) && FINISHED.includes(job.state) && job.followup_reviewed_at === null;
}

/** Whether monitoring imported by the job can be reviewed (an import or sync that stopped writing). */
export function monitoringReviewable(job: Pick<JobView, "kind" | "approved_at" | "state">): boolean {
  return hasFollowup(job) && FINISHED.includes(job.state);
}

function sum(tally: Record<string, number> | undefined): number {
  return Object.values(tally ?? {}).reduce((total, n) => total + (Number.isFinite(n) ? n : 0), 0);
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

export const POLICY_LABELS: Record<string, string> = {
  suppress: "Automations didn’t run on imported data",
  defer: "Automations were held for this review",
  allow_selected: "Only the chosen automations ran",
  allow_all: "Every automation could run",
};

/** One line saying what happened to automation during the migration. */
export function heldBackText(preview: Pick<FollowupPreview, "policy" | "events">): string {
  const suppressed = sum(preview.events.suppressed);
  const deferred = sum(preview.events.deferred);
  const parts: string[] = [];
  if (deferred) parts.push(`${count(deferred, "event")} held for review`);
  if (suppressed) parts.push(`${count(suppressed, "event")} not passed on`);
  if (preview.events.not_kept) parts.push(`${count(preview.events.not_kept, "more event")} counted but not kept (past the limit per migration)`);
  return parts.length ? `${parts.join(", ")}.` : "Nothing was held back.";
}

/** What a workflow does, as short labels (the ones a person should know about before approving). */
export function effectLabels(workflow: Pick<FollowupWorkflow, "acquires" | "replicates" | "monitors" | "notifies" | "destructive">): { label: string; tone: "warning" | "bad" | "neutral" }[] {
  const out: { label: string; tone: "warning" | "bad" | "neutral" }[] = [];
  if (workflow.destructive) out.push({ label: "Replaces or deletes", tone: "bad" });
  if (workflow.acquires) out.push({ label: "Downloads music", tone: "warning" });
  if (workflow.replicates) out.push({ label: "Copies files", tone: "warning" });
  if (workflow.monitors) out.push({ label: "Starts monitoring", tone: "warning" });
  if (workflow.notifies) out.push({ label: "Sends notifications", tone: "neutral" });
  return out;
}

/** The workflows checked at first: every one the person may approve. */
export function defaultWorkflowIds(workflows: readonly FollowupWorkflow[]): UUID[] {
  return workflows.filter((w) => w.can_approve).map((w) => w.id);
}

/** How many pending events the chosen workflows would receive between them (each event replays once). */
export function chosenEvents(preview: Pick<FollowupPreview, "event_types" | "workflows">, chosen: readonly UUID[]): number {
  const types = new Set(preview.workflows.filter((w) => chosen.includes(w.id)).flatMap((w) => w.event_types));
  return preview.event_types.filter((t) => types.has(t.event_type)).reduce((total, t) => total + t.pending, 0);
}

export function followupResultText(result: Pick<FollowupResult, "replayed" | "remaining" | "discarded">): string {
  const parts = [result.replayed ? `Ran the chosen automations on ${count(result.replayed, "event")}` : "Reviewed without running any automation"];
  if (result.discarded) parts.push(`${count(result.discarded, "event")} discarded`);
  if (result.remaining) parts.push(`${count(result.remaining, "event")} left for the next batch`);
  return `${parts.join("; ")}.`;
}

export const MONITORING_KIND_LABELS: Record<MonitoringKind, { one: string; many: string }> = {
  artists: { one: "monitored artist", many: "monitored artists" },
  releases: { one: "monitored release", many: "monitored releases" },
  collections: { one: "collection", many: "collections" },
  targets: { one: "monitoring target", many: "monitoring targets" },
  subscriptions: { one: "playlist subscription", many: "playlist subscriptions" },
  profiles: { one: "suggested monitoring profile", many: "suggested monitoring profiles" },
};

/** "3 monitored artists, 1 playlist subscription" (kinds with nothing are left out). */
export function monitoringItemsText(items: Partial<Record<MonitoringKind, number>>, kinds: readonly MonitoringKind[] = MONITORING_KINDS): string {
  const parts = kinds.filter((k) => (items[k] ?? 0) > 0).map((k) => count(items[k] ?? 0, MONITORING_KIND_LABELS[k].one, MONITORING_KIND_LABELS[k].many));
  return parts.length ? parts.join(", ") : "nothing";
}

/** "84 hours" → "3 days 12 hours". */
export function windowText(hours: number): string {
  const h = Math.max(0, Math.round(hours));
  if (h < 24) return count(h, "hour");
  const days = Math.floor(h / 24);
  const rest = h % 24;
  return rest ? `${count(days, "day")} ${count(rest, "hour")}` : count(days, "day");
}

/** What starting the imported monitoring costs in catalog requests (an estimate, said as one). */
export function requestsText(preview: Pick<MonitoringPreview, "requests" | "stagger">): string {
  const r = preview.requests;
  const first = `About ${count(r.first_checks, "catalog request")} for the first checks, spread over ${windowText(preview.stagger.window_hours)}`;
  const then = r.per_week ? `, then about ${r.per_week.toLocaleString("en-US")} a week (${r.per_day.toLocaleString("en-US")} a day)` : "";
  return `${first}${then}. The server allows ${r.daily_budget.toLocaleString("en-US")} a day and has used ${r.used_today.toLocaleString("en-US")} today.`;
}

/** The kinds that have something waiting (what "Start monitoring" offers). */
export function waitingKinds(items: Partial<Record<MonitoringKind, number>>): ActivationKind[] {
  return ACTIVATION_KINDS.filter((k) => (items[k] ?? 0) > 0);
}

export function activationText(result: Pick<ActivationResult, "activated" | "limited" | "failed" | "remaining">): string {
  const started = monitoringItemsText(result.activated, ACTIVATION_KINDS);
  const parts = [started === "nothing" ? "Nothing was started" : `Started ${started}`];
  if (result.limited) parts.push(`${count(result.limited, "item")} over a limit stayed paused`);
  if (result.failed.length) parts.push(`${count(result.failed.length, "item")} couldn’t start`);
  if (result.remaining) parts.push(`${count(result.remaining, "item")} left: start the next batch`);
  return `${parts.join("; ")}.`;
}

export function qualityAnalysisText(result: QualityAnalysisResult): string {
  const files = result.analysis.files ?? 0;
  if (result.requested) return `Asked Sonara Quality to analyze ${count(result.requested, "file")}${files ? ` of the ${count(files, "imported file")}` : ""}.`;
  if (files) return `All ${count(files, "imported file")} were already asked for or analyzed.`;
  return "This migration brought in no audio files to analyze.";
}

/** A plan preset file's content, or why it isn't one (the server checks the rest: nothing of one server, the
 * categories, modes and policies). */
export function parsePlanPreset(text: string): { preset: PlanPreset } | { error: string } {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { error: "This file isn’t JSON." };
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return { error: "This file isn’t a migration plan." };
  const record = data as Record<string, unknown>;
  if (record.format !== "sonara-migration-plan") return { error: "This isn’t a Sonara migration plan (its format isn’t “sonara-migration-plan”)." };
  if (typeof record.name !== "string" || !record.name.trim()) return { error: "The plan has no name." };
  if (!record.plan || typeof record.plan !== "object" || Array.isArray(record.plan)) return { error: "The file has no plan settings." };
  return { preset: record as unknown as PlanPreset };
}

/** "io.github.open-sonara.plan.plex-to-sonara@1.0.0" → the template id and version. */
export function parseTemplateRef(ref: string | null): { id: string; version: string | null } | null {
  if (!ref) return null;
  const at = ref.lastIndexOf("@");
  return at > 0 ? { id: ref.slice(0, at), version: ref.slice(at + 1) || null } : { id: ref, version: null };
}

/** A 422's field messages as lines a person can act on ("plan.matching.api_key: plan templates never hold …"). */
export function presetProblemLines(fields: Record<string, string[]>): string[] {
  return Object.entries(fields).flatMap(([where, messages]) => messages.map((m) => `${where.replace(/^content\./, "")}: ${m}`));
}
