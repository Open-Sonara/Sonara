/** Sonara Flow (Phase 29): helpers for the run history (cursor pages, the state filter). */
import { EXECUTION_STATES } from "./run-states";
import type { FlowExecutionState, FlowExecutionSummary } from "./types";

export const HISTORY_PAGE_SIZE = 50;

export interface ExecutionPage {
  items: FlowExecutionSummary[];
  next_cursor: string | null;
}

/**
 * The loaded pages as one list. A run that started while you were reading shifts the pages, so the same execution
 * can come back on the next page: it's listed once, at its first place.
 */
export function flattenExecutionPages(pages: readonly ExecutionPage[] | undefined): FlowExecutionSummary[] {
  const seen = new Set<string>();
  const out: FlowExecutionSummary[] = [];
  for (const page of pages ?? []) {
    for (const item of page.items) {
      if (seen.has(item.id)) continue;
      seen.add(item.id);
      out.push(item);
    }
  }
  return out;
}

/** The cursor for the next page, or undefined when there is none (React Query stops there). */
export function nextExecutionCursor(page: ExecutionPage | undefined): string | undefined {
  return page?.next_cursor || undefined;
}

export type StateFilter = "all" | FlowExecutionState;

/** The `?state=` filter from the address; anything unknown means all. */
export function parseStateFilter(value: string | null | undefined): StateFilter {
  return value && (EXECUTION_STATES as string[]).includes(value) ? (value as FlowExecutionState) : "all";
}

/** The history address with a state filter (keeps the path, drops the filter for "all"). */
export function historyHref(path: string, state: StateFilter): string {
  return state === "all" ? path : `${path}?state=${state}`;
}
