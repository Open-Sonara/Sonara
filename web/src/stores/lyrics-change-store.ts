import { create } from "zustand";
import type { LyricsCandidate } from "@/lib/api/types";
import { clampOffset } from "@/lib/lyrics/preview";

/** The track whose lyrics are being changed, and how to name it. */
export interface LyricsChangeTarget {
  trackId: string;
  /** "Title · Artist", for headings. */
  title: string;
}

export interface LyricsPreview extends LyricsChangeTarget {
  candidate: LyricsCandidate;
  /** The timing offset being tried (positive shows each line later). */
  offsetMs: number;
  /** The line "tap to set the offset" times, when someone picked one (null: the next line to come). */
  tapLine: number | null;
}

/** What's open on top of the preview: the confirmation, or the sync editor prefilled with the candidate. */
export type LyricsChangeStep = "preview" | "confirm" | "sync";

interface LyricsChangeState {
  chooser: LyricsChangeTarget | null;
  preview: LyricsPreview | null;
  step: LyricsChangeStep;
  openChooser: (target: LyricsChangeTarget) => void;
  closeChooser: () => void;
  startPreview: (target: LyricsChangeTarget, candidate: LyricsCandidate) => void;
  setOffset: (offsetMs: number) => void;
  nudge: (deltaMs: number) => void;
  setTapLine: (line: number | null) => void;
  setStep: (step: LyricsChangeStep) => void;
  endPreview: () => void;
}

/**
 * Changing a track's lyrics (Phase 32a): the chooser listing the candidates, and the preview of one against the
 * song. Nothing here is saved; the official lyrics change only when the person confirms.
 */
export const useLyricsChangeStore = create<LyricsChangeState>()((set) => ({
  chooser: null,
  preview: null,
  step: "preview",
  openChooser: (target) => set({ chooser: target }),
  closeChooser: () => set({ chooser: null }),
  startPreview: (target, candidate) =>
    set({ chooser: null, step: "preview", preview: { ...target, candidate, offsetMs: candidate.current ? candidate.offset_ms : 0, tapLine: null } }),
  setOffset: (offsetMs) => set((s) => (s.preview ? { preview: { ...s.preview, offsetMs: clampOffset(offsetMs) } } : {})),
  nudge: (deltaMs) => set((s) => (s.preview ? { preview: { ...s.preview, offsetMs: clampOffset(s.preview.offsetMs + deltaMs) } } : {})),
  setTapLine: (line) => set((s) => (s.preview ? { preview: { ...s.preview, tapLine: line } } : {})),
  setStep: (step) => set({ step }),
  endPreview: () => set({ preview: null, step: "preview" }),
}));
