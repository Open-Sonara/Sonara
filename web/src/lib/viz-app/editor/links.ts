/**
 * Sonara Visualizer (Phase 44): where the preset editor is. Tiny on purpose: pages that link to it load nothing of it.
 * Link only while `vizBuilt("editor")` and `capabilities.can_edit`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetRef } from "../types";

export const EDITOR_BASE = "/visualizer/edit";
/** The address of a preset that doesn't exist yet. */
export const NEW_PRESET = "new";

export function editorHref(ref: PresetRef): string {
  return `${EDITOR_BASE}/${encodeURIComponent(ref)}`;
}

/** A new preset; with `from`, it starts as a copy of that one. */
export function newPresetHref(from?: PresetRef): string {
  return `${EDITOR_BASE}/${NEW_PRESET}${from ? `?from=${encodeURIComponent(from)}` : ""}`;
}
