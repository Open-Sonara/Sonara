/** Sonara Flow (Phase 29): reading an execution's steps for the timeline. */
import type { FlowStep } from "./types";

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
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
  /** When a Wait wakes, a Wait Until checks again, or a failed step is tried again. */
  wakes: string | null;
  /** When an approval expires, or a Wait Until gives up. */
  expires: string | null;
}

/**
 * When a waiting step wakes or gives up (the server's `wake_at` and `expires_at`). An approval's wake-up is its
 * expiry, so only that is shown.
 */
export function stepTiming(step: Pick<FlowStep, "state" | "node_type" | "wake_at" | "expires_at">): StepTiming | null {
  if (step.state !== "waiting") return null;
  const valid = (value: string | null | undefined) => (value && !Number.isNaN(Date.parse(value)) ? value : null);
  const expires = valid(step.expires_at);
  const wakes = isApprovalStep(step) ? null : valid(step.wake_at);
  return wakes || expires ? { wakes, expires } : null;
}

export function isApprovalStep(step: Pick<FlowStep, "node_type">): boolean {
  return step.node_type === "logic.approval";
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
