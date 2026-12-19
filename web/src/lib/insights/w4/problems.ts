/**
 * Sonara Insights (Phase 43): what the server didn't accept of a dashboard or a report (422), at the widget it's about.
 * Not desktop-synced; no `next/*` imports.
 */
import { isApiError } from "@/lib/api/errors";
import { sentence } from "./filter-tree";
import type { DashboardConfig, Widget } from "./types";

const IN_SECTION = /^config\.sections\[(\d+)\]\.widgets\[(\d+)\]/;
const FLAT = /^config\.widgets\[(\d+)\]/;

/** It was deleted, taken back, or was never there: what is still shown of it goes too. */
export const isGone = (error: unknown): boolean => isApiError(error) && (error.status === 404 || error.status === 422);

export function widgetProblems(error: unknown, config: Pick<DashboardConfig, "sections"> | { widgets: Widget[] }): { at: Map<string, string>; rest: string[] } {
  const at = new Map<string, string>();
  const rest: string[] = [];
  if (!isApiError(error)) return { at, rest };
  for (const [path, messages] of Object.entries(error.fields)) {
    const text = messages.map(sentence).join(" ");
    const inSection = IN_SECTION.exec(path);
    const flat = FLAT.exec(path);
    const widget = "sections" in config ? inSection && config.sections[Number(inSection[1])]?.widgets[Number(inSection[2])] : flat && config.widgets[Number(flat[1])];
    if (widget) at.set(widget.id, [at.get(widget.id), text].filter(Boolean).join(" "));
    else rest.push(text);
  }
  return { at, rest };
}
