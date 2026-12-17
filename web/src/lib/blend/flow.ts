/**
 * Sonara Blend (Phase 42) for Sonara Flow's editor: what the `blend` picker lists, every Blend the person is in, archived
 * ones last and marked (a workflow that names one can still be read; its steps say that the Blend is archived).
 * Not desktop-synced; no `next/*` imports.
 */
import { blendsApi } from "./api";
import { blendKeys } from "./keys";
import type { Blend } from "./types";

const PAGE = 100;
const MAX_PAGES = 5;

async function list(): Promise<Blend[]> {
  const found: Blend[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < MAX_PAGES; page++) {
    const answer = await blendsApi.list({ status: "all", limit: PAGE, cursor });
    found.push(...answer.items);
    cursor = answer.next_cursor;
    if (!cursor) break;
  }
  const open = found.filter((b) => blendPickerHint(b) !== "archived");
  return [...open, ...found.filter((b) => blendPickerHint(b) === "archived")];
}

export const blendPickerApi = { list };

export const blendPickerKeys = { list: [...blendKeys.list, "flow"] as const };

export function blendPickerHint(blend: Pick<Blend, "status">): string | undefined {
  if (blend.status === "archived" || blend.status === "expired") return "archived";
  return blend.status === "paused" ? "paused" : undefined;
}
