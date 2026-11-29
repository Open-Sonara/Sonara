/** Sonara Flow (Phase 29): reading an execution's steps for the timeline. */
import type { FlowApproval, FlowExecution, FlowStep } from "./types";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function isoAt(output: Record<string, unknown> | null, keys: string[]): string | null {
  for (const key of keys) {
    const value = output?.[key];
    if (typeof value === "string" && !Number.isNaN(Date.parse(value))) return value;
  }
  return null;
}

/** What a simulated action says it would have done (`{simulated: true, would: "…"}`), or null. */
export function simulatedText(step: Pick<FlowStep, "simulated" | "output">): string | null {
  if (!step.simulated) return null;
  const would = record(step.output)?.would;
  return typeof would === "string" && would.trim() ? would.trim() : null;
}

/** The rest of a "Would …" sentence: "Add 'Song' to 'Gym'" → "add 'Song' to 'Gym'" (acronyms keep their capitals). */
export function wouldSentence(text: string): string {
  const rest = text.trim().replace(/^would\s+/i, "");
  return /^[A-Z][a-z]/.test(rest) ? rest.charAt(0).toLowerCase() + rest.slice(1) : rest;
}

export interface StepTiming {
  /** When a Wait wakes, or a Wait Until checks next. */
  wakes: string | null;
  /** When a Wait Until or an approval gives up. */
  expires: string | null;
}

/**
 * When a waiting step wakes or gives up, from its output (`wake_at`, `next_check_at`, `deadline`, `expires_at`) or,
 * for an approval, the pending approval of its execution.
 */
export function stepTiming(step: Pick<FlowStep, "state" | "node_type" | "output">, approval?: Pick<FlowApproval, "expires_at"> | null): StepTiming | null {
  if (step.state !== "waiting") return null;
  const output = record(step.output);
  const wakes = isoAt(output, ["wake_at", "next_check_at", "resume_at"]);
  const expires = approval?.expires_at ?? isoAt(output, ["expires_at", "deadline", "timeout_at"]);
  return wakes || expires ? { wakes, expires } : null;
}

export function isApprovalStep(step: Pick<FlowStep, "node_type">): boolean {
  return step.node_type === "logic.approval";
}

/**
 * Executions this one started (sub-workflows, "Run another workflow"), from the `execution_id` their steps return.
 * The execution itself has no list of children.
 */
export function childExecutions(execution: Pick<FlowExecution, "id" | "steps">): { id: string; label: string }[] {
  const seen = new Set<string>([execution.id]);
  const out: { id: string; label: string }[] = [];
  for (const step of execution.steps) {
    const id = record(step.output)?.execution_id;
    if (typeof id !== "string" || !UUID.test(id) || seen.has(id)) continue;
    seen.add(id);
    out.push({ id, label: step.label || step.node_id });
  }
  return out;
}

/** "Item 3" for the third For Each item (indexes count from 0). */
export function itemLabel(index: number | null): string | null {
  return index === null || index < 0 ? null : `Item ${index + 1}`;
}

/** Whether a step's output is worth showing (not empty). */
export function hasOutput(output: unknown): boolean {
  if (output === null || output === undefined) return false;
  if (Array.isArray(output)) return output.length > 0;
  if (typeof output === "object") return Object.keys(output).length > 0;
  return true;
}
