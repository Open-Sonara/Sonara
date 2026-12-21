/**
 * The server's analysis of the file, read at the playback position: for browsers without live analysis, for songs that
 * play as an embedded video and for displays. 16 bands at 20 values a second, so the spectrum is coarse and there's no
 * waveform, but it's this recording's real sound.
 */
import { STORED_BANDS, type StoredAnalysis } from "../codec";
import { AdaptiveGain, applyBandMap, createBandMap, type BandMap } from "../features";
import { MAX_HZ, MIN_HZ, spectrumToDb, type AnalysisFrame } from "../frame";
import type { FrameSource } from "./types";

export interface StoredSource extends FrameSource {
  /** Gives the analysis of the track that plays, or null with the reason why there is none (yet). */
  setAnalysis(trackId: string | null, analysis: StoredAnalysis | null, reason?: string | null): void;
}

const NONE = "There is no stored analysis of this track.";

/** How many of the (sorted) times are at or before `t`. */
function passed(times: number[], t: number): number {
  let lo = 0;
  let hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function createStoredSource(): StoredSource {
  let analysis: StoredAnalysis | null = null;
  let reason: string | null = NONE;
  let trackId: string | null = null;
  let offset = 0;
  let last = -1;
  let map: BandMap | null = null;
  let places = new Float32Array(0);
  const now = new Float32Array(STORED_BANDS);
  const gains = [new AdaptiveGain(0.12, 0.01), new AdaptiveGain(0.09, 0.008), new AdaptiveGain(0.025, 0.002), new AdaptiveGain(0.18, 0.012)];
  const listeners = new Set<() => void>();

  /** Where each bin of the frame's spectrum lies among the 16 bands. */
  const prepare = (frame: AnalysisFrame) => {
    if (places.length === frame.bins && map?.sampleRate === frame.sampleRate) return;
    places = new Float32Array(frame.bins);
    const span = Math.log(MAX_HZ / MIN_HZ);
    for (let i = 0; i < frame.bins; i += 1) {
      const hz = ((i + 0.5) * frame.sampleRate) / 2 / frame.bins;
      places[i] = hz > MAX_HZ * 1.2 ? -1 : Math.max(0, Math.min(STORED_BANDS - 1, (Math.log(Math.max(1, hz) / MIN_HZ) / span) * STORED_BANDS - 0.5));
    }
    map = createBandMap(frame.bands.length, frame.bins, frame.sampleRate);
  };

  const amplitudeOf = (from: number, to: number) => {
    let power = 0;
    // Higher bands are wider: the same density carries more power there.
    for (let b = from; b < to; b += 1) if (now[b] > 0) power += Math.pow(10, spectrumToDb(now[b]) / 10) * (2 + b * b);
    return Math.sqrt(power);
  };

  return {
    id: "stored",
    kind: "frame",
    basis: "stored",
    get beatBasis() {
      return analysis?.bpm ? ("estimated" as const) : ("none" as const);
    },
    state: () => ({ ready: analysis !== null, reason: analysis ? null : reason }),
    open: () => undefined,
    close: () => undefined,
    onChange(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setAnalysis(id, next, why = null) {
      trackId = id;
      analysis = next;
      reason = next ? null : (why ?? NONE);
      last = -1;
      for (const gain of gains) gain.reset();
      for (const listener of [...listeners]) listener();
    },
    setOffset(ms) {
      offset = ms / 1000;
    },
    delay: () => ({ ms: offset * 1000, clamped: false }),
    read(frame, position, _now, dt) {
      const a = analysis;
      // The analysis of the song before must not go on under the next one.
      if (!a || (frame.trackId !== null && trackId !== null && frame.trackId !== trackId)) return false;
      const t = Math.max(0, position - offset);
      if (t * 1000 > a.covers_ms) return false;
      prepare(frame);
      const at = Math.min(a.frames - 1, t * a.fps);
      const i = Math.floor(at);
      const j = Math.min(a.frames - 1, i + 1);
      const f = at - i;
      const mix = (list: Uint8Array) => (list[i] + (list[j] - list[i]) * f) / 255;
      for (let b = 0; b < STORED_BANDS; b += 1) {
        const from = a.bands[i * STORED_BANDS + b];
        now[b] = (from + (a.bands[j * STORED_BANDS + b] - from) * f) / 255;
      }
      for (let k = 0; k < frame.bins; k += 1) {
        const place = places[k];
        const b = Math.floor(place);
        frame.spectrum[k] = place < 0 ? 0 : now[b] + (now[Math.min(STORED_BANDS - 1, b + 1)] - now[b]) * (place - b);
      }
      if (frame.spectrumL !== frame.spectrum) {
        frame.spectrumL.set(frame.spectrum);
        frame.spectrumR.set(frame.spectrum);
      }
      frame.hasSpectrum = true;
      frame.hasStereo = false;
      frame.hasWaveform = false;
      applyBandMap(map!, frame.spectrum, frame.bands);
      frame.rms = mix(a.levels);
      frame.peak = Math.min(1, frame.rms * 1.8);
      frame.bass = gains[0].next(amplitudeOf(0, 5), dt);
      frame.mid = gains[1].next(amplitudeOf(5, 12), dt);
      frame.treble = gains[2].next(amplitudeOf(12, STORED_BANDS), dt);
      frame.energy = gains[3].next(frame.rms, dt);
      frame.bassRaw = Math.max(now[0], now[1], now[2]);
      frame.midRaw = Math.max(now[6], now[8], now[10]);
      frame.trebleRaw = Math.max(now[12], now[14]);
      frame.balance = Math.max(-1, Math.min(1, (a.balance[i] - 128) / 127));
      frame.flux = mix(a.flux);
      frame.centroid = mix(a.centroid);
      frame.loudness = a.loudness[i] ? (a.loudness[i] / 255) * 70 - 70 : null;
      frame.lift = 0.08;

      const jumped = last < 0 || t < last || t - last > 0.5;
      const beats = passed(a.beats, t);
      frame.onset = !jumped && passed(a.onsets, t) > passed(a.onsets, last);
      frame.beat = !jumped && beats > passed(a.beats, last);
      last = t;
      frame.bpm = a.bpm;
      frame.bpmConfidence = a.bpm ? a.bpm_confidence : 0;
      const before = a.beats[beats - 1];
      const after = a.beats[beats];
      frame.beatPhase = before !== undefined && after !== undefined && after > before ? (t - before) / (after - before) : 0;

      let section = -1;
      for (let s = 0; s < a.sections.length; s += 1) if (t >= a.sections[s].start && t < a.sections[s].end) section = s;
      if (section < 0) frame.section = null;
      else if (frame.section?.index !== section) frame.section = { kind: a.sections[section].kind, index: section, basis: "estimated" };
      return true;
    },
  };
}
