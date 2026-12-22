/**
 * Sonara Visualizer (Phase 44): what the timeline editor keeps on this device between visits: a draft of changes that
 * weren't saved (decisions §13: autosave to a local draft), the proposals somebody dismissed, and how they like to work
 * (zoom, snapping, the preview). Never anything that isn't the person's own.
 * Not desktop-synced; no `next/*` imports.
 */
import type { TimelineDocument } from "@/lib/visualizer/scene/types";
import { safeStorage } from "@/lib/utils/safe-storage";

const PREFIX = "sonara.viz.timeline";

export interface Draft {
  /** The version the changes were made from. */
  version: number;
  document: TimelineDocument;
  at: number;
}

const key = (what: string, timelineId: string) => `${PREFIX}.${what}.${timelineId}`;

function read<T>(name: string): T | null {
  const text = safeStorage.getItem(name);
  if (!text) return null;
  try {
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}

export function loadDraft(timelineId: string): Draft | null {
  const draft = read<Draft>(key("draft", timelineId));
  return draft && typeof draft.version === "number" && draft.document && typeof draft.document === "object" ? draft : null;
}

export function keepDraft(timelineId: string, draft: Draft): void {
  safeStorage.setItem(key("draft", timelineId), JSON.stringify(draft));
}

export function dropDraft(timelineId: string): void {
  safeStorage.removeItem(key("draft", timelineId));
}

export function loadDismissed(timelineId: string): string[] {
  const list = read<unknown>(key("dismissed", timelineId));
  return Array.isArray(list) ? list.filter((x): x is string => typeof x === "string").slice(0, 200) : [];
}

export function keepDismissed(timelineId: string, ids: readonly string[]): void {
  if (ids.length) safeStorage.setItem(key("dismissed", timelineId), JSON.stringify(ids.slice(0, 200)));
  else safeStorage.removeItem(key("dismissed", timelineId));
}

export interface EditorPrefs {
  zoom: number | null;
  snap: boolean;
  preview: boolean;
}

const DEFAULT_PREFS: EditorPrefs = { zoom: null, snap: true, preview: false };

export function loadPrefs(): EditorPrefs {
  const p = read<Partial<EditorPrefs>>(`${PREFIX}.prefs`) ?? {};
  return {
    zoom: typeof p.zoom === "number" && p.zoom > 0 ? p.zoom : DEFAULT_PREFS.zoom,
    snap: typeof p.snap === "boolean" ? p.snap : DEFAULT_PREFS.snap,
    preview: typeof p.preview === "boolean" ? p.preview : DEFAULT_PREFS.preview,
  };
}

export function keepPrefs(prefs: EditorPrefs): void {
  safeStorage.setItem(`${PREFIX}.prefs`, JSON.stringify(prefs));
}
