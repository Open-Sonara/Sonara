/**
 * Sonara Time Machine (Phase 41): how the Overview (`../overview.tsx`) shows the server's blocks
 * (`GET /timemachine/overview` → `blocks: [{ name, data }]`, in the server's order). Each web area keeps a map of
 * panels by block name in its own file (`w1.tsx`, `w2.tsx`, `w3.tsx`); the Overview renders each block through
 * `{ ...W1, ...W2, ...W3 }` and leaves out a block that has no panel. A panel renders nothing when its block has nothing
 * to show (the server never sends placeholders, so that's rare); one that throws is left out too.
 */
import type { ComponentType } from "react";
import type { Overview } from "@/lib/timemachine/types";

/** What a panel gets: its block's `data` as the server sent it, and the whole overview (other blocks, today, tz). */
export interface OverviewPanelProps<T = unknown> {
  data: T;
  overview: Overview;
}

/** A panel for one server block. */
export type OverviewPanel = ComponentType<OverviewPanelProps>;

/** Types a panel by its block's data: `export const PANELS = { coverage: panel<CoverageBlock>(CoveragePanel) }`. */
export function panel<T>(component: ComponentType<OverviewPanelProps<T>>): OverviewPanel {
  return component as unknown as OverviewPanel;
}

/** The data of the block named `name`, when the server sent it. */
export function block<T>(overview: Overview, name: string): T | null {
  const found = overview.blocks.find((b) => b.name === name);
  return found ? (found.data as T) : null;
}
