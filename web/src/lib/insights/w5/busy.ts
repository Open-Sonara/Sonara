/**
 * Sonara Insights (Phase 43), W5: previews ask again whenever something in a form changes. The server may say "in a moment":
 * 503 `busy` when counting a whole report for others takes longer than it lets somebody wait (it goes on from there at the next
 * question), and 429 when somebody changes a lot in a minute. Both answers come when they are asked for again, so a form waits
 * instead of showing an error. Not desktop-synced; no `next/*` imports.
 */
import { isApiError } from "@/lib/api/errors";
import { retryInsights } from "../api";

const TRIES = 8;

export function isBusy(error: unknown): boolean {
  return isApiError(error) && error.status === 503 && error.details?.reason === "busy";
}

/** For queries whose answer may take several questions. */
export function retryBusy(failures: number, error: unknown): boolean {
  return isBusy(error) || (isApiError(error) && error.status === 429) ? failures < TRIES : retryInsights(failures, error);
}

export function busyDelay(failures: number, error: unknown): number {
  const asked = isApiError(error) ? error.retryAfterSeconds : null;
  return Math.min(15_000, asked ? asked * 1000 : 1000 * 2 ** failures);
}
