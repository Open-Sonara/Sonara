/**
 * Sonara Visualizer (Phase 44): a preset's document. Its shape is the engine's (`lib/visualizer/scene/types.ts`); until both
 * branches are together only what every document has is named here. After the merge this file is one line:
 * `export type { PresetDocument } from "@/lib/visualizer/scene/types";` (a type, so nothing of the engine is loaded).
 * Not desktop-synced; no `next/*` imports.
 */
export interface PresetDocument {
  format: "sonara.visualizer.preset";
  version: number;
  meta: { name: string; description?: string; author?: string; license?: string; category?: string; tags?: string[] };
  [part: string]: unknown;
}
