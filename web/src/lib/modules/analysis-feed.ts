/**
 * What a component with `audio.analysis` gets (Phase 44; MODULES.md, "Components for the Visualizer"; the server's
 * `services/modules/protocol.py` says the same as a contract): up to 60 `analysis` messages a second from the page's one
 * analysis (`lib/viz-app/hub.ts`), never the sound itself.
 *
 * Every message carries `basis`, where its numbers come from. When there's nothing to analyse, that is said once, with the
 * reason, and again when it changes: a component never gets made-up numbers. Arrays are transferred, not copied.
 *
 * `waveform`, `left` and `right` are the sound's own shape, close to the sound itself: they're sent only when the person
 * lets apps have it (Visualizer settings, `privacy.waveform_to_apps`, as the live socket does for readers), else null.
 */
import type { AnalysisFrame, AnalysisHub, Subscription } from "@/lib/visualizer";
import type { AnalysisNeeds } from "@/lib/visualizer/analysis/sources/types";
import type { Ticker } from "@/lib/visualizer/render/ticker";

export const ANALYSIS_PER_SECOND = 60;
/** Points of `waveform`, `left` and `right`: the newest 2,048 samples (43 ms at 48 kHz), every fourth. */
export const WAVEFORM_POINTS = 512;
const NEEDS: AnalysisNeeds = { levels: true, spectrum: true, waveform: true, stereo: true, tempo: true, fftSize: 2048, rate: ANALYSIS_PER_SECOND };
const WITHOUT_WAVEFORM: AnalysisNeeds = { ...NEEDS, waveform: false };
/** Sources take a moment to connect: before this, "nothing to analyse" isn't worth a message. */
const NOTHING_AFTER_MS = 500;
const NOTHING = "There’s nothing to analyse at the moment.";
const SAMPLE = "A sample signal is on show, not your music.";

export interface AnalysisMessage extends Record<string, unknown> {
  type: "analysis";
  seq: number | null;
  track_id: string | null;
  position_ms: number | null;
  playing: boolean | null;
  basis: "measured" | "estimated" | "stored" | "none";
  beat_basis: "measured" | "estimated" | "stored" | "none";
  /** A sentence for people, with `basis: "none"`. */
  reason: string | null;
  /** 32, log-spaced from 30 Hz to 16 kHz, 0–1. */
  bands: Float32Array | null;
  /** −1…1. A stored analysis has none. */
  waveform: Float32Array | null;
  left: Float32Array | null;
  right: Float32Array | null;
  levels: Record<"bass" | "mid" | "treble" | "energy" | "rms" | "peak" | "flux" | "centroid", number> &
    Record<"loudness" | "balance" | "width", number | null> | null;
  /** `count` and `onsets` go up by one each time: compare them, no message then loses a beat. */
  beat: { count: number; onsets: number; bpm: number | null; confidence: number; phase: number } | null;
}

function points(samples: Float32Array): Float32Array<ArrayBuffer> {
  const out = new Float32Array(WAVEFORM_POINTS);
  const step = samples.length / WAVEFORM_POINTS;
  for (let i = 0; i < WAVEFORM_POINTS; i += 1) out[i] = samples[Math.floor(i * step)] ?? 0;
  return out;
}

const plain = (basis: AnalysisFrame["basis"]) => (basis === "simulated" ? "none" : basis);

/** A frame as a message, and what to hand over with it. `withWaveform`: whether the person lets apps have the waveform. */
export function analysisMessage(frame: AnalysisFrame, withWaveform = true): { message: AnalysisMessage; transfer: Transferable[] } {
  const bands = new Float32Array(frame.bands);
  const waveform = withWaveform && frame.hasWaveform ? points(frame.waveform) : null;
  const sides = withWaveform && frame.hasWaveform && frame.hasStereo;
  const left = sides ? points(frame.waveformL) : null;
  const right = sides ? points(frame.waveformR) : null;
  const { bass, mid, treble, energy, rms, peak, flux, centroid, loudness } = frame;
  return {
    message: {
      type: "analysis",
      seq: frame.seq,
      track_id: frame.trackId,
      position_ms: Math.round(frame.position * 1000),
      playing: frame.playing,
      basis: plain(frame.basis),
      beat_basis: plain(frame.beatBasis),
      reason: null,
      bands,
      waveform,
      left,
      right,
      levels: { bass, mid, treble, energy, rms, peak, flux, centroid, loudness, balance: frame.hasStereo ? frame.balance : null, width: frame.hasStereo ? frame.width : null },
      beat: { count: frame.beats, onsets: frame.onsets, bpm: frame.bpm, confidence: frame.bpmConfidence, phase: frame.beatPhase },
    },
    transfer: [bands, waveform, left, right].flatMap((list) => (list ? [list.buffer] : [])),
  };
}

export function nothingToAnalyse(reason: string): AnalysisMessage {
  return {
    type: "analysis",
    seq: null,
    track_id: null,
    position_ms: null,
    playing: null,
    basis: "none",
    beat_basis: "none",
    reason,
    bands: null,
    waveform: null,
    left: null,
    right: null,
    levels: null,
    beat: null,
  };
}

export type AnalysisPost = (message: AnalysisMessage, transfer: Transferable[]) => void;

/** Where the analysis comes from; tests bring their own. */
export interface FeedSources {
  hub(): Promise<AnalysisHub>;
  ticker(): Promise<Pick<Ticker, "add">>;
  /** Whether the person lets apps have the waveform. Without an answer: no. */
  waveform?(): Promise<boolean>;
}

const page: FeedSources = {
  hub: () => import("@/lib/viz-app/hub").then((m) => m.pageHub()),
  ticker: () => import("@/lib/visualizer/render/ticker").then((m) => m.windowTicker()),
  waveform: () => import("@/lib/viz-app/api").then((m) => m.vizApi.settings()).then((answer) => answer.settings.privacy.waveform_to_apps === true),
};

export interface AnalysisFeed {
  /** Something plays (again). After a pause the feed lets go of the analysis by itself. */
  wake(): void;
  stop(): void;
}

/**
 * Feeds one component while it can be seen. It sleeps when nothing plays and the values have fallen to zero, and on a hidden
 * page (the ticker rests there).
 */
export function startAnalysisFeed(post: AnalysisPost, sources: FeedSources = page): AnalysisFeed {
  let stopped = false;
  let entry: ReturnType<Ticker["add"]> | null = null;
  let subscription: Subscription | null = null;
  let hub: AnalysisHub | null = null;
  let seen = -1;
  let nothingSince: number | null = null;
  let said: string | null = null;
  let withWaveform = false;

  const nothing = (now: number, reason: string | null) => {
    nothingSince ??= now;
    if (now - nothingSince < NOTHING_AFTER_MS) return;
    const sentence = reason ?? NOTHING;
    if (sentence === said) return;
    said = sentence;
    post(nothingToAnalyse(sentence), []);
  };

  const tick = (now: number): boolean => {
    if (!hub || stopped) return false;
    subscription ??= hub.subscribe(withWaveform ? NEEDS : WITHOUT_WAVEFORM);
    const frame = hub.frame(now);
    const resting = hub.idle;
    if (frame.basis === "none") {
      if (frame.playing) nothing(now, hub.status().reason);
    } else if (frame.basis === "simulated") nothing(now, SAMPLE);
    else if (frame.seq !== seen || !frame.playing) {
      // While it plays, once per analysed frame; after a pause every frame, as the values fall.
      if (seen === -1 && !frame.playing && resting) return rest();
      seen = frame.seq;
      nothingSince = said = null;
      const { message, transfer } = analysisMessage(frame, withWaveform);
      post(message, transfer);
    }
    return resting ? rest() : true;
  };

  const rest = (): boolean => {
    subscription?.stop();
    subscription = null;
    seen = -1;
    return false;
  };

  // Without the waveform until the person's answer is known; with it, the analysis is asked for again.
  sources.waveform?.().then(
    (allowed) => {
      if (stopped || allowed === withWaveform) return;
      withWaveform = allowed;
      subscription?.stop();
      subscription = null;
    },
    () => undefined,
  );
  Promise.all([sources.hub(), sources.ticker()]).then(
    ([theHub, ticker]) => {
      if (stopped) return;
      hub = theHub;
      entry = ticker.add({ maxFps: ANALYSIS_PER_SECOND, tick });
    },
    () => {
      if (!stopped) post(nothingToAnalyse("The analysis couldn’t be loaded. Reload the page to try again."), []);
    },
  );

  return {
    wake: () => void entry?.wake(),
    stop: () => {
      stopped = true;
      entry?.remove();
      entry = null;
      rest();
    },
  };
}
