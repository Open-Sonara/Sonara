/**
 * Sonara Visualizer (Phase 44), editor: the draft kept in this browser while somebody edits, so a closed tab, a crash or a
 * lost connection loses nothing. One per person and preset; it goes when the preset is saved or the person drops it.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetDocument } from "@/lib/visualizer/scene/types";

export interface Draft {
  /** The preset's version the changes were made from (0 for a new one). */
  version: number;
  /** When it was written, ms since 1970. */
  at: number;
  doc: PresetDocument;
}

const PREFIX = "sonara.visualizer.draft";
const key = (user: string, ref: string) => `${PREFIX}.${user}.${ref}`;

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // storage switched off
  }
}

export function readDraft(user: string, ref: string): Draft | null {
  const raw = storage()?.getItem(key(user, ref));
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as Partial<Draft>;
    if (typeof value.version !== "number" || typeof value.at !== "number" || !value.doc || typeof value.doc !== "object") return null;
    return value as Draft;
  } catch {
    return null;
  }
}

/** False when the browser didn't keep it (full or switched off): the page says so. */
export function writeDraft(user: string, ref: string, draft: Draft): boolean {
  const store = storage();
  if (!store) return false;
  try {
    store.setItem(key(user, ref), JSON.stringify(draft));
    return true;
  } catch {
    return false;
  }
}

export function dropDraft(user: string, ref: string): void {
  try {
    storage()?.removeItem(key(user, ref));
  } catch {
    // nothing to do: it stays until the next save
  }
}
