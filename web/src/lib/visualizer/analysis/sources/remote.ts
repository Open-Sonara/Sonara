/** Frames that another device or tab sends (displays, overlays). The transport calls `push`; levels glide between messages. */
import { applyFrame, type Bytes, type FrameMessage } from "../codec";
import { glide } from "../features";
import { createFrame, dbToSpectrum, MAX_HZ, MIN_HZ, spectrumToDb, type AnalysisFrame, type Basis } from "../frame";
import type { FrameSource } from "./types";

export interface RemoteSource extends FrameSource {
  push(message: FrameMessage<Bytes>): void;
  /** The connection ended or the other side stopped: `reason` for people. */
  end(reason: string | null): void;
}

/** Without a message for this long there is nothing to show. */
const STALE_MS = 1500;

const GLIDING = ["bass", "mid", "treble", "bassRaw", "midRaw", "trebleRaw", "energy", "rms", "peak", "flux", "centroid", "width", "balance"] as const;

export function createRemoteSource(): RemoteSource {
  const target = createFrame(512);
  let last: FrameMessage<Bytes> | null = null;
  let heardAt = -Infinity;
  let reason: string | null = "Nothing is being sent yet.";
  let beats = -1;
  let onsets = -1;
  let pendingBeat = false;
  let pendingOnset = false;
  let fresh = false;
  const listeners = new Set<() => void>();
  const changed = () => {
    for (const listener of [...listeners]) listener();
  };

  /** The spectrum is drawn from the 32 bands, with their display weighting taken off again. */
  const spectrumFromBands = (frame: AnalysisFrame) => {
    const span = Math.log(MAX_HZ / MIN_HZ);
    const count = frame.bands.length;
    for (let i = 0; i < frame.bins; i += 1) {
      const hz = ((i + 0.5) * frame.sampleRate) / 2 / frame.bins;
      const place = Math.max(0, Math.min(count - 1, (Math.log(Math.max(1, hz) / MIN_HZ) / span) * count - 0.5));
      const b = Math.floor(place);
      const value = frame.bands[b] + (frame.bands[Math.min(count - 1, b + 1)] - frame.bands[b]) * (place - b);
      frame.spectrum[i] = value <= 0 || hz > MAX_HZ * 1.2 ? 0 : dbToSpectrum(spectrumToDb(value) - 3 * Math.log2(Math.max(20, hz) / 1000));
    }
    if (frame.spectrumL !== frame.spectrum) {
      frame.spectrumL.set(frame.spectrum);
      frame.spectrumR.set(frame.spectrum);
    }
  };

  return {
    id: "remote",
    kind: "frame",
    get basis(): Basis {
      return last?.basis ?? "none";
    },
    get beatBasis(): Basis {
      return last?.bt ? "estimated" : "none";
    },
    state: () => ({ ready: last !== null, reason: last ? null : reason }),
    open: () => undefined,
    close: () => undefined,
    onChange(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    push(message) {
      // Out of order: drop it. Far behind: the sender started again.
      if (last && message.n <= last.n && last.n - message.n < 1000) return;
      const first = last === null || last.basis !== message.basis;
      last = message;
      fresh = true;
      applyFrame(message, target);
      if (message.bt) {
        if (beats >= 0 && message.bt[0] > beats) pendingBeat = true;
        if (onsets >= 0 && message.bt[1] > onsets) pendingOnset = true;
        beats = message.bt[0];
        onsets = message.bt[1];
      }
      if (first) changed();
    },
    end(why) {
      last = null;
      reason = why;
      beats = onsets = -1;
      changed();
    },
    read(frame, _position, now, dt) {
      if (fresh) {
        heardAt = now;
        fresh = false;
      }
      if (!last || now - heardAt > STALE_MS) return false;
      // Messages come 10–30 times a second.
      const k = glide(dt, 0.03);
      for (let i = 0; i < GLIDING.length; i += 1) frame[GLIDING[i]] += (target[GLIDING[i]] - frame[GLIDING[i]]) * k;
      frame.lift = target.lift;
      frame.loudness = target.loudness;
      for (let i = 0; i < frame.bands.length; i += 1) frame.bands[i] += (target.bands[i] - frame.bands[i]) * k;
      spectrumFromBands(frame);
      frame.hasSpectrum = Boolean(last.bd);
      frame.hasStereo = false;
      frame.hasWaveform = Boolean(last.wf);
      if (last.wf) {
        const step = target.waveform.length / Math.max(1, frame.waveform.length);
        for (let i = 0; i < frame.waveform.length; i += 1) frame.waveform[i] = target.waveform[Math.floor(i * step)];
      }
      frame.beat = pendingBeat;
      frame.onset = pendingOnset;
      pendingBeat = pendingOnset = false;
      frame.bpm = target.bpm;
      frame.bpmConfidence = target.bpmConfidence;
      if (frame.bpm) frame.beatPhase = frame.beat ? 0 : (frame.beatPhase + (dt * frame.bpm) / 60) % 1;
      return true;
    },
  };
}
