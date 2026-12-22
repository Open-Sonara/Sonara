/**
 * Where the visualizer's analysis listens (Phase 44). The audio engine says here when its Web Audio bus carries the
 * music; `lib/visualizer/analysis/sources/live.ts` hangs its own dead-end nodes behind it while somebody looks.
 *
 * Nothing here touches the sound: no node is created or connected in this file, and nothing a listener does can reach
 * the audio engine's code (every callback is caught). The older `spectrum.ts` analyser stays as it is.
 */
import { usesSoundProcessing } from "@/lib/player/sound";

export interface AnalysisTap {
  context: BaseAudioContext;
  /** The bus both decks and a handed-over music video play into: after normalization, EQ and fades, before volume. */
  node: AudioNode;
}

export type AnalysisSupport = { state: "ready" | "pending" | "unavailable"; reason: string | null };

/** Why there's no live analysis on iPhone and iPad while the sound doesn't go through Web Audio. */
export const NO_SOUND_PROCESSING =
  "On iPhone and iPad the music plays without Web Audio, so that it keeps playing in the background. It goes through Web Audio once “Equalizer, crossfades and volume normalization” is on in Settings → Playback, under “On this iPhone or iPad”; the music then stops when the browser leaves the screen.";
export const NO_WEB_AUDIO = "This browser doesn’t offer the Web Audio API.";

let tap: AnalysisTap | null = null;
let problem: string | null = null;
const listeners = new Set<() => void>();

/** Called by the audio engine when its graph carries the music, can't be built, or goes away. Never throws. */
export function setAnalysisSource(next: AnalysisTap | null, reason: string | null = null): void {
  tap = next;
  problem = next ? null : reason;
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch {
      // A visualizer that fails while (dis)connecting must not stop the player.
    }
  }
}

/** The bus to listen to, or null while there is none. */
export function analysisSource(): AnalysisTap | null {
  return tap;
}

/** Whether live analysis is possible here. `pending`: the audio graph starts with the first play. */
export function analysisSupport(): AnalysisSupport {
  if (tap) return { state: "ready", reason: null };
  if (problem) return { state: "unavailable", reason: problem };
  if (typeof window !== "undefined") {
    if (!("AudioContext" in window)) return { state: "unavailable", reason: NO_WEB_AUDIO };
    if (!usesSoundProcessing()) return { state: "unavailable", reason: NO_SOUND_PROCESSING };
  }
  return { state: "pending", reason: null };
}

/** Runs `listener` whenever the source appears, changes or goes away. Returns the unsubscribe function. */
export function onAnalysisSource(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
