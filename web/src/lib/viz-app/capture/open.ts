/**
 * Sonara Visualizer (Phase 44): opening "Save a picture or clip" from wherever a picture is shown. The player's view (U1)
 * calls `openVizCapture(() => source)` from its button and mounts `<VizCaptureHost />` once
 * (`components/visualizer/capture/capture-dialog.tsx`); the dialog asks the getter when it opens and again just before it
 * saves, so it always takes what is on screen then. Light: nothing of the engine.
 * Not desktop-synced; no `next/*` imports.
 */
import { create } from "zustand";
import type { CaptureSource } from "./record";

/** What is on screen now; null when there is no picture (the dialog says so). */
export type CaptureSourceGetter = () => CaptureSource | null;

interface CaptureState {
  source: CaptureSourceGetter | null;
  /** "picture" or "clip": which part the dialog opens with. */
  start: "picture" | "clip";
}

export const useVizCapture = create<CaptureState>(() => ({ source: null, start: "picture" }));

export function openVizCapture(source: CaptureSourceGetter, start: "picture" | "clip" = "picture"): void {
  useVizCapture.setState({ source, start });
}

export function closeVizCapture(): void {
  useVizCapture.setState({ source: null });
}
