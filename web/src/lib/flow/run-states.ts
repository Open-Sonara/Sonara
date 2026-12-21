/**
 * Sonara Flow (Phase 29): words and tones for execution and step states, reasons, origins and durations. The pages
 * only show what the server reports; nothing here guesses a state.
 */
import type { FlowAccess, FlowExecutionState, FlowOrigin, FlowScope, FlowStepState } from "./types";

/** The chip tones: the four of `ToneBadge`, plus `active` for work in progress. */
export type FlowTone = "good" | "warning" | "bad" | "neutral" | "active";

const EXECUTION: Record<FlowExecutionState, { label: string; tone: FlowTone }> = {
  pending: { label: "Pending", tone: "neutral" },
  running: { label: "Running", tone: "active" },
  waiting: { label: "Waiting", tone: "active" },
  awaiting_approval: { label: "Awaiting approval", tone: "warning" },
  completed: { label: "Completed", tone: "good" },
  partial: { label: "Partially completed", tone: "warning" },
  failed: { label: "Failed", tone: "bad" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  timed_out: { label: "Timed out", tone: "bad" },
  skipped: { label: "Skipped", tone: "neutral" },
};

const STEP: Record<FlowStepState, { label: string; tone: FlowTone }> = {
  pending: { label: "Pending", tone: "neutral" },
  running: { label: "Running", tone: "active" },
  waiting: { label: "Waiting", tone: "active" },
  completed: { label: "Done", tone: "good" },
  failed: { label: "Failed", tone: "bad" },
  skipped: { label: "Skipped", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

/** Every execution state, in the order the history filter lists them. */
export const EXECUTION_STATES: FlowExecutionState[] = [
  "running",
  "pending",
  "waiting",
  "awaiting_approval",
  "completed",
  "partial",
  "failed",
  "timed_out",
  "cancelled",
  "skipped",
];

export function executionStateLabel(state: FlowExecutionState | string): string {
  return EXECUTION[state as FlowExecutionState]?.label ?? humanize(state);
}

export function executionStateTone(state: FlowExecutionState | string): FlowTone {
  return EXECUTION[state as FlowExecutionState]?.tone ?? "neutral";
}

export function stepStateLabel(state: FlowStepState | string): string {
  return STEP[state as FlowStepState]?.label ?? humanize(state);
}

export function stepStateTone(state: FlowStepState | string): FlowTone {
  return STEP[state as FlowStepState]?.tone ?? "neutral";
}

const ACTIVE = new Set<string>(["pending", "running", "waiting", "awaiting_approval"]);
const RETRYABLE = new Set<string>(["failed", "cancelled", "timed_out"]);

/** Still going: pending, running, waiting or awaiting approval. These can be cancelled. */
export function isExecutionActive(state: FlowExecutionState | string): boolean {
  return ACTIVE.has(state);
}

/** Retry starts a new execution with the same trigger: offered for failed, cancelled and timed-out ones. */
export function canRetryExecution(state: FlowExecutionState | string): boolean {
  return RETRYABLE.has(state);
}

/** How often to refresh a list or page while something in it is still active (ms), otherwise no polling. */
export function executionPollInterval(states: readonly string[], everyMs = 4000): number | false {
  return states.some((s) => ACTIVE.has(s)) ? everyMs : false;
}

const REASONS: Record<string, string> = {
  suspended: "Flow was stopped with the emergency stop",
  workflow_suspended: "The workflow was suspended",
  disabled: "Flow is turned off",
  rate_limited: "The workflow reached its runs-per-hour limit",
  rate_limit: "The workflow reached its runs-per-hour limit",
  cooldown: "The workflow is cooling down after its last run",
  duplicate: "This event already started the workflow",
  dedup: "This event already started the workflow",
  depth: "Too many workflows started each other in a row (maximum depth)",
  max_depth: "Too many workflows started each other in a row (maximum depth)",
  loop_prevented: "Stopped a loop: this workflow had already run earlier in the chain",
  loop: "Stopped a loop: this workflow had already run earlier in the chain",
  chain_events: "Events caused by workflows don’t start this workflow",
  concurrency: "Too many executions of this workflow at once",
  permission_missing: "The workflow’s owner lacks a permission a step needs",
  interrupted: "Sonara restarted while a step was running",
  cancelled: "Cancelled",
  cancelled_by_user: "Cancelled by a person",
  timeout: "Ran longer than its time limit",
  approval_rejected: "The approval was rejected",
  approval_expired: "Nobody decided the approval in time",
  stopped: "A Stop step ended the workflow",
  "limit_reached:actions": "Reached the limit of action steps per execution",
  "limit_reached:max_actions": "Reached the limit of action steps per execution",
  "limit_reached:loop_items": "A For Each had more items than allowed",
  "limit_reached:max_loop_items": "A For Each had more items than allowed",
  "limit_reached:minutes": "Ran longer than its time limit",
  "limit_reached:max_minutes": "Ran longer than its time limit",
  "limit_reached:daily_acquisitions": "Reached the workflow’s daily acquisition limit",
  "limit_reached:daily_insights": "Reached the workflow’s daily limit for Insights",
  insights_disabled: "Insights is turned off, for this server or for the workflow’s owner",
  device_offline: "The device isn’t connected",
  visualizer_disabled: "The Visualizer is turned off, for this server or for the person it’s for",
  visualizer_no_answer: "The device didn’t answer: Sonara may be asleep there, or an older version",
  visualizer_off: "The Visualizer is switched off on that device",
  visualizer_not_open: "The Visualizer isn’t open on that device",
  visualizer_unavailable: "What is open on that device has no Visualizer",
  visualizer_not_found: "The device couldn’t load the preset or the collection",
  visualizer_failed: "The device couldn’t do it",
  visualizer_strong: "The preset has strong flashing, which isn’t allowed there",
  visualizer_kind_off: "The preset is of a kind the person switched off",
  visualizer_no_display: "No display is connected",
  lights_disabled: "Lights are turned off on this server",
  not_available: "This server doesn’t have what the step needs",
  personal_data: "System workflows only use what is wholly about the server, not what somebody listened to",
};

/** A readable reason for a stored reason code; unknown codes are shown as they are, made readable. */
export function reasonLabel(reason: string | null | undefined): string | null {
  if (!reason) return null;
  const known = REASONS[reason];
  if (known) return known;
  if (reason.startsWith("limit_reached:")) return `Reached a limit (${humanize(reason.slice("limit_reached:".length))})`;
  // Free text from the server (a sentence) is kept as it is.
  return /\s/.test(reason) ? reason : humanize(reason);
}

const ORIGINS: Record<FlowOrigin, string | null> = {
  user: null,
  template: "From a template",
  import: "Imported",
  registry: "From the registry",
};

/** A badge for where a workflow came from; null for ones people made here. */
export function originLabel(origin: FlowOrigin | string): string | null {
  return origin in ORIGINS ? ORIGINS[origin as FlowOrigin] : humanize(origin);
}

const SCOPES: Record<FlowScope, string> = { personal: "Personal", shared: "Shared", system: "System" };

export function scopeLabel(scope: FlowScope | string): string {
  return SCOPES[scope as FlowScope] ?? humanize(scope);
}

export const ACCESS_OPTIONS: { value: FlowAccess; label: string; description: string }[] = [
  { value: "view", label: "Can view", description: "See the workflow and its run history." },
  { value: "run", label: "Can run", description: "Also start it by hand." },
  { value: "edit", label: "Can edit", description: "Also change and publish it." },
];

export function accessLabel(access: FlowAccess | string): string {
  return ACCESS_OPTIONS.find((a) => a.value === access)?.label ?? humanize(access);
}

/** Milliseconds as "0.4 s", "12 s", "3 min 5 s" or "2 h 4 min"; an em dash when unknown. */
export function formatMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return ms === 0 ? "0 s" : `${Math.max(0.1, Math.round(ms / 100) / 10)} s`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds < 10 ? Math.round(seconds * 10) / 10 : Math.round(seconds)} s`;
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours > 0) return minutes ? `${hours} h ${minutes} min` : `${hours} h`;
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

/** "snake_case" → "Snake case". */
export function humanize(code: string): string {
  const text = code.replace(/[_.:-]+/g, " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : code;
}
