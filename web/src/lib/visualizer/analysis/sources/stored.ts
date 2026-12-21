/**
 * The server's analysis of the file, read at the playback position: for browsers without live analysis, for songs that
 * play as an embedded video and for displays. 16 bands at 20 values a second, so the spectrum is coarse and there's no
 * waveform, but it's this recording's real sound.
 *
 * Everything that depends on what came before (gain, lift) is worked out once for the whole song when it arrives. So a
 * moment looks the same however it was reached: at any speed, after a seek, at the second listening.
 */
import { STORED_BANDS, type StoredAnalysis } from "../codec";
import { amplitudeToLevel, applyBandMap, createBandMap, createGains, glide, liftFor, RANGES, WINDOW_POWER, type BandMap } from "../features";
import { dbToSpectrum, MAX_HZ, MIN_HZ, SPECTRUM_MAX_DB, SPECTRUM_MIN_DB, spectrumToDb, type AnalysisFrame } from "../frame";
import type { FrameSource } from "./types";

export interface StoredSource extends FrameSource {
  /** Gives the analysis of the track that plays, or null with the reason why there is none (yet). */
  setAnalysis(trackId: string | null, analysis: StoredAnalysis | null, reason?: string | null): void;
}

const NONE = "There is no stored analysis of this track.";
/** A frame looks at the sound this far around its moment. */
const REACH_S = 0.025;
/** Onsets weaker than this (of 255) don't count: live analysis wouldn't have heard them either. */
const FAINT_ONSET = 50;
/** Frames the crest factor looks back over: 3 seconds. */
const DYNAMICS_S = 3;
/** The position may end this much after the last value. */
const AFTER_S = 0.25;
/** Bin width of the analysis the bands were measured with (2048 points at 48 kHz). */
const BIN_HZ = 48_000 / 2048;

/** How many of the (sorted) times are at or before `t`. */
function passed(times: readonly number[], t: number): number {
  let lo = 0;
  let hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** Hz of a band's lower edge (`STORED_BANDS`: the upper edge of the last one). */
const edge = (band: number) => MIN_HZ * Math.pow(MAX_HZ / MIN_HZ, band / STORED_BANDS);

/** What each byte of `bands` means as power per bin. */
const POWER = Float32Array.from({ length: 256 }, (_, b) => (b ? Math.pow(10, spectrumToDb(b / 255) / 10) : 0));

/** How many bins of each band lie between two frequencies. */
function shares(from: number, to: number): Float32Array {
  return Float32Array.from({ length: STORED_BANDS }, (_, b) => Math.max(0, Math.min(to, edge(b + 1)) - Math.max(from, edge(b))) / BIN_HZ);
}

const KEYS = ["bass", "mid", "treble", "energy", "bassRaw", "midRaw", "trebleRaw", "lift"] as const;
type Prepared = Record<(typeof KEYS)[number], Float32Array>;

/** Levels as live analysis would have them, had it listened from the beginning. */
function prepare(a: StoredAnalysis): Prepared {
  const make = () => new Float32Array(a.frames);
  const out: Prepared = { bass: make(), mid: make(), treble: make(), energy: make(), bassRaw: make(), midRaw: make(), trebleRaw: make(), lift: make() };
  const gains = createGains();
  const low = shares(RANGES.from, RANGES.bass);
  const middle = shares(RANGES.bass, RANGES.mid);
  const high = shares(RANGES.mid, RANGES.to);
  const tilt = Array.from({ length: STORED_BANDS }, (_, b) => (3 / (SPECTRUM_MAX_DB - SPECTRUM_MIN_DB)) * Math.log2(Math.sqrt(edge(b) * edge(b + 1)) / 1000));
  const dt = 1 / a.fps;
  let top = 0.78;
  for (let i = 0; i < a.frames; i += 1) {
    let bass = 0;
    let mid = 0;
    let treble = 0;
    let loudest = 0;
    for (let b = 0; b < STORED_BANDS; b += 1) {
      const byte = a.bands[i * STORED_BANDS + b];
      if (!byte) continue;
      const power = POWER[byte];
      bass += power * low[b];
      mid += power * middle[b];
      treble += power * high[b];
      loudest = Math.max(loudest, byte / 255 + tilt[b]);
    }
    bass = Math.sqrt((2 * bass) / WINDOW_POWER);
    mid = Math.sqrt((2 * mid) / WINDOW_POWER);
    treble = Math.sqrt((2 * treble) / WINDOW_POWER);
    out.bassRaw[i] = amplitudeToLevel(bass);
    out.midRaw[i] = amplitudeToLevel(mid);
    out.trebleRaw[i] = amplitudeToLevel(treble);
    out.bass[i] = gains.bass.next(bass, dt);
    out.mid[i] = gains.mid.next(mid, dt);
    out.treble[i] = gains.treble.next(treble, dt);
    out.energy[i] = gains.level.next((a.levels[i] / 255) ** 2, dt);
    if (loudest > 0.12) top += (loudest - top) * glide(dt, loudest > top ? 0.25 : 9);
    out.lift[i] = liftFor(Math.min(1, top));
  }
  return out;
}

export function createStoredSource(): StoredSource {
  let analysis: StoredAnalysis | null = null;
  let ready: Prepared | null = null;
  let reason: string | null = NONE;
  let trackId: string | null = null;
  let offset = 0;
  /** Position of the newest events given out. */
  let last = -1;
  let map: BandMap | null = null;
  /** Per bin: the band below it and how much of the way it is to the next, −1 = above everything. */
  let bands = new Int8Array(0);
  let parts = new Float32Array(0);
  /** The moment that is read: frames `i` and `j`, how far a falling value is on its way, and how far a rising one. */
  let i = 0;
  let j = 0;
  let falling = 0;
  let rising = 0;
  const now = new Float32Array(STORED_BANDS);
  const listeners = new Set<() => void>();

  const layOut = (frame: AnalysisFrame) => {
    if (parts.length === frame.bins && map?.sampleRate === frame.sampleRate) return;
    bands = new Int8Array(frame.bins);
    parts = new Float32Array(frame.bins);
    const span = Math.log(MAX_HZ / MIN_HZ);
    for (let k = 0; k < frame.bins; k += 1) {
      const hz = ((k + 0.5) * frame.sampleRate) / 2 / frame.bins;
      const place = Math.max(0, Math.min(STORED_BANDS - 1, (Math.log(Math.max(1, hz) / MIN_HZ) / span) * STORED_BANDS - 0.5));
      bands[k] = hz > MAX_HZ * 1.2 ? -1 : Math.floor(place);
      parts[k] = place - Math.floor(place);
    }
    map = createBandMap(frame.bands.length, frame.bins, frame.sampleRate);
  };

  /** The newest onset in (from, to], or −1. */
  const onsetIn = (a: StoredAnalysis, from: number, to: number) => {
    const count = passed(a.onsets, to);
    return count > 0 && a.onsets[count - 1] > from ? a.onsets[count - 1] : -1;
  };

  /**
   * Between two frames values glide, but not into a hit: a frame knows a drum up to 25 ms early, and gliding there
   * would show it 75 ms early. So rises wait for the onset and then happen at once.
   */
  const find = (a: StoredAnalysis, t: number) => {
    const at = Math.min(a.frames - 1, t * a.fps);
    i = Math.floor(at);
    j = Math.min(a.frames - 1, i + 1);
    falling = rising = at - i;
    const here = i / a.fps;
    if (i > 0 && onsetIn(a, t, here + REACH_S) > 0) {
      // Frame i has heard a hit that comes only now.
      j = i;
      i -= 1;
      falling = 1;
      rising = 0;
      return;
    }
    const onset = onsetIn(a, here + REACH_S, j / a.fps + REACH_S);
    if (onset > 0) rising = t >= onset ? 1 : 0;
  };

  const between = (from: number, to: number) => from + (to - from) * (to > from ? rising : falling);
  const mix = (list: Uint8Array) => between(list[i], list[j]) / 255;

  const dynamics = (a: StoredAnalysis): number => {
    if (!a.peaks) return 0;
    let top = 0;
    let power = 0;
    const from = Math.max(0, i - DYNAMICS_S * a.fps);
    for (let k = from; k <= i; k += 1) {
      if (a.peaks[k] > top) top = a.peaks[k];
      power += (a.levels[k] / 255) ** 4;
    }
    const peak = (top / 255) ** 2;
    const mean = Math.sqrt(power / (i - from + 1));
    return peak > 1e-4 && mean > 1e-5 ? Math.max(0, Math.min(40, 20 * Math.log10(peak / mean))) : 0;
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
      ready = next && prepare(next);
      reason = next ? null : (why ?? NONE);
      last = -1;
      for (const listener of [...listeners]) listener();
    },
    setOffset(ms) {
      offset = ms / 1000;
    },
    delay: () => ({ ms: offset * 1000, clamped: false }),
    read(frame, position) {
      const a = analysis;
      // The analysis of the song before must not go on under the next one.
      if (!a || !ready || (frame.trackId !== null && trackId !== null && frame.trackId !== trackId)) return false;
      // The correction is time in the room; at double speed twice as much of the song goes by in it.
      const t = Math.max(0, position - offset * frame.rate);
      if (t > a.covers_ms / 1000 + AFTER_S) return false;
      layOut(frame);
      find(a, t);

      for (let b = 0; b < STORED_BANDS; b += 1) now[b] = between(a.bands[i * STORED_BANDS + b], a.bands[j * STORED_BANDS + b]) / 255;
      for (let k = 0; k < frame.bins; k += 1) {
        const b = bands[k];
        frame.spectrum[k] = b < 0 ? 0 : now[b] + (now[b < STORED_BANDS - 1 ? b + 1 : b] - now[b]) * parts[k];
      }
      if (frame.spectrumL !== frame.spectrum) {
        frame.spectrumL.set(frame.spectrum);
        frame.spectrumR.set(frame.spectrum);
      }
      frame.hasSpectrum = true;
      frame.hasStereo = false;
      frame.hasWaveform = false;
      applyBandMap(map!, frame.spectrum, frame.bands);
      for (let k = 0; k < KEYS.length; k += 1) frame[KEYS[k]] = between(ready[KEYS[k]][i], ready[KEYS[k]][j]);
      frame.rms = mix(a.levels) ** 2;
      // Without its own values: music peaks about 9 dB above its average.
      frame.peak = Math.min(1, a.peaks ? mix(a.peaks) ** 2 : frame.rms * 2.8);
      frame.balance = Math.max(-1, Math.min(1, (a.balance[i] + (a.balance[j] - a.balance[i]) * falling - 128) / 127));
      frame.width = a.width ? mix(a.width) : 0;
      frame.dynamics = dynamics(a);
      frame.flux = mix(a.flux);
      frame.centroid = mix(a.centroid);
      frame.loudness = a.loudness[i] ? (a.loudness[i] / 255) * 70 - 70 : null;

      // A clock may step back a few milliseconds; the beat it already gave must not come twice.
      const back = last - t;
      const jumped = last < 0 || back > 0.1 || -back > 0.5 * Math.max(1, frame.rate);
      const beats = passed(a.beats, t);
      frame.onset = false;
      if (!jumped && back <= 0) for (let k = passed(a.onsets, last); k < a.onsets.length && a.onsets[k] <= t; k += 1) if (!a.onset_levels || a.onset_levels[k] >= FAINT_ONSET) frame.onset = true;
      frame.beat = !jumped && back <= 0 && beats > passed(a.beats, last);
      if (jumped || back <= 0) last = t;
      frame.bpm = a.bpm;
      frame.bpmConfidence = a.bpm ? a.bpm_confidence : 0;
      const before = a.beats[beats - 1];
      const after = a.beats[beats];
      // Beats stop in long silences: there's no phase across a gap.
      frame.beatPhase = a.bpm && before !== undefined && after > before && after - before < 150 / a.bpm ? (t - before) / (after - before) : 0;

      let section = -1;
      for (let s = 0; s < a.sections.length; s += 1) if (t >= a.sections[s].start && t < a.sections[s].end) section = s;
      if (section < 0) frame.section = null;
      else if (frame.section?.index !== section) frame.section = { kind: a.sections[section].kind, index: section, basis: "estimated" };
      return true;
    },
  };
}

/** What a byte of a stored band is on the frame's scale; for writing analyses (tests, the lab). */
export const storedByte = (powerPerBin: number) => Math.round(255 * (powerPerBin > 0 ? dbToSpectrum(10 * Math.log10(powerPerBin)) : 0));
