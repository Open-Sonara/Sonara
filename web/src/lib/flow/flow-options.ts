/**
 * Sonara Flow (Phase 29): a workflow's own limits (`options`) and the server-wide settings group `flow`. The checks
 * mirror the documented rules so mistakes show at once; the server stays authoritative.
 */
import type { FieldErrors } from "@/lib/utils/validation";
import type { FlowOptions, FlowSettings } from "./types";

export const RETRY_MAX_ATTEMPTS = 5;
export const RETRY_MAX_BACKOFF_S = 3600;
export const DEFAULT_RETRY = { attempts: 0, backoff_s: 30 } as const;

/** The options dialog's form. `null` = use the server-wide default; NaN = a number field left empty. */
export interface OptionsDraft {
  cooldown_s: number;
  max_runs_per_hour: number | null;
  chain_events: "default" | "allow" | "block";
  timeout_minutes: number | null;
  max_actions: number | null;
  daily_acquisitions: number | null;
  daily_insights: number | null;
  concurrency: number;
  retry_attempts: number;
  retry_backoff_s: number;
  /** When a failed action has no `error` path: end the run, or let the other branches finish. */
  on_failure: "stop" | "continue";
}

export function optionsToDraft(options: FlowOptions | null | undefined): OptionsDraft {
  const o = options ?? {};
  return {
    cooldown_s: o.cooldown_s ?? 0,
    max_runs_per_hour: o.max_runs_per_hour ?? null,
    chain_events: o.chain_events === true ? "allow" : o.chain_events === false ? "block" : "default",
    timeout_minutes: o.timeout_minutes ?? null,
    max_actions: o.max_actions ?? null,
    daily_acquisitions: o.daily_acquisitions ?? null,
    daily_insights: o.daily_insights ?? null,
    concurrency: o.concurrency ?? 1,
    retry_attempts: o.retry?.attempts ?? DEFAULT_RETRY.attempts,
    retry_backoff_s: o.retry?.backoff_s ?? DEFAULT_RETRY.backoff_s,
    on_failure: o.on_failure === "continue" ? "continue" : "stop",
  };
}

export function draftToOptions(draft: OptionsDraft): FlowOptions {
  return {
    cooldown_s: draft.cooldown_s,
    max_runs_per_hour: draft.max_runs_per_hour,
    chain_events: draft.chain_events === "default" ? null : draft.chain_events === "allow",
    timeout_minutes: draft.timeout_minutes,
    max_actions: draft.max_actions,
    daily_acquisitions: draft.daily_acquisitions,
    daily_insights: draft.daily_insights,
    concurrency: draft.concurrency,
    retry: { attempts: draft.retry_attempts, backoff_s: draft.retry_backoff_s },
    on_failure: draft.on_failure,
  };
}

function wholeNumber(value: number | null, { min, max, optional }: { min: number; max?: number; optional?: boolean }): string | null {
  if (value === null) return optional ? null : "Enter a number.";
  if (!Number.isFinite(value)) return optional ? "Enter a number, or clear the field to use the server default." : "Enter a number.";
  if (!Number.isInteger(value)) return "Use a whole number.";
  if (value < min) return min === 0 ? "Use 0 or more." : `Use at least ${min}.`;
  if (max !== undefined && value > max) return `Use at most ${max.toLocaleString("en-US")}.`;
  return null;
}

/** Checks the options form. `limits` are the server-wide ceilings, when you may read them. */
export function validateOptionsDraft(draft: OptionsDraft, limits?: Partial<FlowSettings> | null): FieldErrors {
  const errors: FieldErrors = {};
  const put = (key: keyof OptionsDraft, message: string | null) => {
    if (message) errors[key] = message;
  };
  put("cooldown_s", wholeNumber(draft.cooldown_s, { min: 0 }));
  put("max_runs_per_hour", wholeNumber(draft.max_runs_per_hour, { min: 1, optional: true }));
  put("timeout_minutes", wholeNumber(draft.timeout_minutes, { min: 1, max: limits?.max_minutes, optional: true }));
  put("max_actions", wholeNumber(draft.max_actions, { min: 1, max: limits?.max_actions, optional: true }));
  put("daily_acquisitions", wholeNumber(draft.daily_acquisitions, { min: 0, optional: true }));
  put("daily_insights", wholeNumber(draft.daily_insights, { min: 0, max: 1000, optional: true }));
  put("concurrency", wholeNumber(draft.concurrency, { min: 1, max: limits?.max_concurrent }));
  put("retry_attempts", wholeNumber(draft.retry_attempts, { min: 0, max: RETRY_MAX_ATTEMPTS }));
  put("retry_backoff_s", wholeNumber(draft.retry_backoff_s, { min: 1, max: RETRY_MAX_BACKOFF_S }));
  return errors;
}

/** Checks the server-wide settings form. */
export function validateFlowSettings(value: FlowSettings): FieldErrors {
  const errors: FieldErrors = {};
  const rules: [keyof FlowSettings, number][] = [
    ["max_concurrent", 1],
    ["max_depth", 0],
    ["max_actions", 1],
    ["max_minutes", 1],
    ["max_runs_per_hour", 1],
    ["max_loop_items", 1],
    ["daily_acquisitions", 0],
    ["daily_insights", 0],
    ["history_days", 1],
  ];
  for (const [key, min] of rules) {
    const message = wholeNumber(value[key] as number, { min });
    if (message) errors[key] = message;
  }
  return errors;
}

/** "Server default: 60" style hints (or a plain "the server default" when you can't read the settings). */
export function defaultHint(value: number | boolean | null | undefined, unit = ""): string {
  if (value === null || value === undefined) return "Leave empty to use the server default.";
  const text = typeof value === "boolean" ? (value ? "on" : "off") : `${value.toLocaleString("en-US")}${unit ? ` ${unit}` : ""}`;
  return `Leave empty to use the server default (${text}).`;
}
