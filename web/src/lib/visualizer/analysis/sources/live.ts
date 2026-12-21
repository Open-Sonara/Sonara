/**
 * Live analysis of what this page plays. A branch hangs behind the player's bus while somebody looks:
 * `bus → Gain (2 channels) → Delay → Splitter → AnalyserNode L, R` and one short analyser for onsets. It's a dead end:
 * nothing of it leads to the loudspeaker, and nothing of it exists without a subscriber.
 *
 * The delay makes up for `outputLatency` (the analysers hear the sound before the loudspeaker does, much earlier with
 * Bluetooth) plus the device's own correction.
 */
import { analysisSource, analysisSupport, NO_SOUND_PROCESSING, NO_WEB_AUDIO, onAnalysisSource, type AnalysisTap } from "@/lib/player/analysis-tap";
import type { Signal } from "../features";
import type { ResolvedNeeds, SignalSource, SourceState } from "./types";

const MAX_DELAY_S = 1.5;
const ONSET_FFT = 1024;

interface Nodes {
  tap: AnalysisTap;
  input: GainNode;
  delay: DelayNode;
  left: AnalyserNode;
  right: AnalyserNode | null;
  onset: AnalyserNode | null;
}

/** Takes nodes off whatever they feed; a graph that's already gone doesn't matter. */
function unplug(node: AudioNode, from?: AudioNode): void {
  try {
    if (from) from.disconnect(node);
    else node.disconnect();
  } catch {
    // The player closed its context, or the connection never came about.
  }
}

export function createLiveSource(): SignalSource {
  let nodes: Nodes | null = null;
  let needs: ResolvedNeeds | null = null;
  let offsetMs = 0;
  let failure: string | null = null;
  let delay = { ms: 0, clamped: false };
  let latencyCheckedAt = -Infinity;
  /** Everything between the bus and the analysers. */
  const chain: AudioNode[] = [];
  const listeners = new Set<() => void>();

  const analyser = (context: BaseAudioContext, fftSize: number) => {
    const node = context.createAnalyser();
    node.fftSize = fftSize;
    node.smoothingTimeConstant = 0;
    return node;
  };

  const disconnect = () => {
    if (!nodes) return;
    unplug(nodes.input, nodes.tap.node);
    nodes = null;
    for (const node of chain.splice(0)) unplug(node);
  };

  const connect = () => {
    const tap = analysisSource();
    if (!tap || !needs || failure) return;
    try {
      const { context } = tap;
      const input = context.createGain();
      // Explicit: a mono file is copied to both sides instead of leaving the right one silent.
      input.channelCount = 2;
      input.channelCountMode = "explicit";
      input.channelInterpretation = "speakers";
      chain.push(input);
      const line = context.createDelay(MAX_DELAY_S);
      chain.push(line);
      input.connect(line);
      const left = analyser(context, needs.fftSize);
      let right: AnalyserNode | null = null;
      if (needs.stereo) {
        const splitter = context.createChannelSplitter(2);
        chain.push(splitter);
        right = analyser(context, needs.fftSize);
        line.connect(splitter);
        splitter.connect(left, 0);
        splitter.connect(right, 1);
      } else line.connect(left);
      let onset: AnalyserNode | null = null;
      if (needs.tempo && needs.fftSize > ONSET_FFT * 2) {
        onset = analyser(context, ONSET_FFT);
        line.connect(onset);
      }
      nodes = { tap, input, delay: line, left, right, onset };
      latencyCheckedAt = -Infinity;
      applyDelay(true);
      // Last, so a failure above leaves the player's bus untouched.
      tap.node.connect(input);
    } catch {
      disconnect();
      for (const node of chain.splice(0)) unplug(node);
      failure = "The audio engine couldn’t start the analysis.";
    }
  };

  const applyDelay = (now = false) => {
    if (!nodes) return;
    const context = nodes.tap.context as AudioContext;
    const latency = Number.isFinite(context.outputLatency) && context.outputLatency > 0 ? context.outputLatency : (context.baseLatency ?? 0);
    const wanted = (latency || 0) * 1000 + offsetMs;
    const ms = Math.max(0, Math.min(MAX_DELAY_S * 1000, wanted));
    if (!now && Math.abs(ms - delay.ms) < 4 && delay.clamped === wanted < 0) return;
    delay = { ms, clamped: wanted < 0 };
    if (now) nodes.delay.delayTime.value = ms / 1000;
    else nodes.delay.delayTime.setTargetAtTime(ms / 1000, context.currentTime, 0.05);
  };

  const rebuild = () => {
    disconnect();
    failure = null;
    connect();
    for (const listener of [...listeners]) listener();
  };

  let stopWatching: (() => void) | null = null;

  return {
    id: "live",
    kind: "signal",
    basis: "measured",
    get sampleRate() {
      return analysisSource()?.context.sampleRate ?? 48_000;
    },
    state(): SourceState {
      const support = analysisSupport();
      if (failure) return { ready: false, reason: failure, code: "failed" };
      if (support.state === "ready") return { ready: true, reason: null };
      const code = support.state === "pending" ? "not_started" : support.reason === NO_SOUND_PROCESSING ? "ios" : support.reason === NO_WEB_AUDIO ? "no_web_audio" : "failed";
      return { ready: false, reason: support.reason, code };
    },
    onsetSize: (wanted) => (wanted.tempo && wanted.fftSize > ONSET_FFT * 2 ? ONSET_FFT : null),
    open(next) {
      const same = needs && nodes && needs.fftSize === next.fftSize && needs.stereo === next.stereo && needs.tempo === next.tempo;
      needs = { ...next };
      stopWatching ??= onAnalysisSource(rebuild);
      if (!same || nodes?.tap.node !== analysisSource()?.node) {
        disconnect();
        connect();
      }
    },
    close() {
      stopWatching?.();
      stopWatching = null;
      needs = null;
      disconnect();
    },
    onChange(listener) {
      listeners.add(listener);
      // Without a subscriber nobody else watches the tap.
      const stop = onAnalysisSource(() => {
        if (!needs) listener();
      });
      return () => {
        listeners.delete(listener);
        stop();
      };
    },
    setOffset(ms) {
      offsetMs = ms;
      applyDelay();
    },
    delay: () => delay,
    read(signal: Signal) {
      if (!nodes || nodes.left.fftSize !== signal.fftSize) return false;
      const { left, right, onset, tap } = nodes;
      if (tap.context.currentTime - latencyCheckedAt > 1) {
        latencyCheckedAt = tap.context.currentTime;
        applyDelay();
      }
      left.getFloatFrequencyData(signal.dbL);
      left.getFloatTimeDomainData(signal.timeL);
      if (right && signal.stereo) {
        right.getFloatFrequencyData(signal.dbR);
        right.getFloatTimeDomainData(signal.timeR);
      }
      if (onset && signal.onsetDb) onset.getFloatFrequencyData(signal.onsetDb);
      return true;
    },
  };
}
