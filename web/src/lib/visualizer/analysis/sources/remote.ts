/**
 * Frames that another device or tab sends (displays, overlays). The transport calls `push`.
 *
 * Messages come 10–30 times a second and not evenly, so they wait a moment (as long as the way is uneven, 40–150 ms) and
 * play in the sender's time, with values gliding between two of them. Beats don't wait: with a tempo, their phase is
 * moved on by the position that is heard now.
 */
import { blendFrames, type Bytes, type FrameMessage } from "../codec";
import { dbToSpectrum, MAX_HZ, MIN_HZ, spectrumToDb, type AnalysisFrame, type Basis } from "../frame";
import { TEMPO_LOCK } from "../tempo";
import type { Clock, FrameSource } from "./types";

export interface RemoteSource extends FrameSource {
  /** `arrived`: when it came, on the clock of the pictures (`performance.now()`), if it wasn't just now. */
  push(message: FrameMessage<Bytes>, arrived?: number): void;
  /** The connection ended or the other side stopped: `reason` for people. */
  end(reason: string | null): void;
}

/** Without a message for this long there is nothing to show. */
const STALE_MS = 1500;
/** A frame made this much before the newest got lost on the way. */
const TOO_LATE_MS = 1000;
/** A count this far back: the page over there started again. */
const RESTART = 1000;
const QUEUE = 24;
const MIN_WAIT_MS = 40;
const MAX_WAIT_MS = 150;
/** The position may be this far (seconds) from where the frames were before it counts as another place in the song. */
const JUMP_S = 0.5;

interface Queued {
  message: FrameMessage<Bytes>;
  /** When it was made, on this page's clock but for the way it took. */
  at: number;
}

export function createRemoteSource(options: { now?: () => number } = {}): RemoteSource {
  const clock = options.now ?? (() => performance.now());
  /** Oldest first. The first one is what plays; it stays until the next one is due. */
  const queue: Queued[] = [];
  let count = 0;
  let newest: FrameMessage<Bytes> | null = null;
  let heardAt = -Infinity;
  /** Nothing came for a while: something else may take over until there's more. */
  let stale = false;
  let reason: string | null = "Nothing is being sent yet.";
  /** What arrival minus `at` was at its smallest: the clocks' difference plus the shortest way. */
  let offset = Infinity;
  /** How much longer than that the way takes at times. */
  let jitter = 0;
  /** Milliseconds between two messages. */
  let interval = 50;
  let wait = MIN_WAIT_MS;
  let beats = -1;
  let onsets = -1;
  /** Beats counted from the phase, to notice the next one. */
  let beatAt = Number.NaN;
  let places = new Float32Array(0);
  let weights = new Float32Array(0);
  const listeners = new Set<() => void>();
  const changed = () => {
    for (const listener of [...listeners]) listener();
  };

  const clear = () => {
    count = 0;
    offset = Infinity;
    jitter = 0;
    beats = onsets = -1;
    beatAt = Number.NaN;
  };

  const layOut = (frame: AnalysisFrame) => {
    if (places.length === frame.bins) return;
    places = new Float32Array(frame.bins);
    weights = new Float32Array(frame.bins);
    const span = Math.log(MAX_HZ / MIN_HZ);
    const last = frame.bands.length - 1;
    for (let i = 0; i < frame.bins; i += 1) {
      const hz = ((i + 0.5) * frame.sampleRate) / 2 / frame.bins;
      places[i] = hz > MAX_HZ * 1.2 ? -1 : Math.max(0, Math.min(last, (Math.log(Math.max(1, hz) / MIN_HZ) / span) * (last + 1) - 0.5));
      weights[i] = 3 * Math.log2(Math.max(20, hz) / 1000);
    }
  };

  /** The spectrum is drawn from the 32 bands, with their display weighting taken off again. */
  const spectrumFromBands = (frame: AnalysisFrame) => {
    const { bands, spectrum } = frame;
    for (let i = 0; i < frame.bins; i += 1) {
      const place = places[i];
      const b = Math.floor(place);
      const value = place < 0 ? 0 : bands[b] + (bands[b + 1 < bands.length ? b + 1 : b] - bands[b]) * (place - b);
      spectrum[i] = value <= 0 ? 0 : dbToSpectrum(spectrumToDb(value) - weights[i]);
    }
    if (frame.spectrumL !== spectrum) {
      frame.spectrumL.set(spectrum);
      frame.spectrumR.set(spectrum);
    }
  };

  const drop = (n: number) => {
    // The objects go round instead of being thrown away.
    for (let k = 0; k < n; k += 1) queue.push(queue.shift()!);
    count -= n;
  };

  /** Beats on time: the phase as it was over there, moved on to the position that is heard here now. */
  const followBeats = (frame: AnalysisFrame, position: number, message: FrameMessage<Bytes>) => {
    const ahead = (position - message.p) / (frame.rate || 1);
    if (!frame.bpm || frame.bpmConfidence < TEMPO_LOCK || !message.playing || Math.abs(ahead) > 2) {
      beatAt = Number.NaN;
      return false;
    }
    const phase = frame.beatPhase + (ahead * frame.bpm) / 60;
    frame.beatPhase = phase - Math.floor(phase);
    // Beats so far by the count over there; a phase that is corrected by a little mustn't give one twice.
    const at = message.bt![0] + phase;
    const passed = !Number.isNaN(beatAt) && Math.floor(at) > Math.floor(beatAt);
    if (Number.isNaN(beatAt) || at > beatAt || beatAt - at > 0.5) beatAt = at;
    frame.beat = passed;
    return true;
  };

  return {
    id: "remote",
    kind: "frame",
    get basis(): Basis {
      return newest?.basis ?? "none";
    },
    get beatBasis(): Basis {
      return newest?.bt ? (newest.basis === "simulated" ? "simulated" : "estimated") : "none";
    },
    state: () => ({ ready: newest !== null && !stale, reason: newest ? (stale ? "Nothing arrives from the playing device." : null) : reason }),
    open: () => undefined,
    close: () => undefined,
    onChange(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    push(message, arrived = clock()) {
      const at = message.at ?? arrived;
      const before = newest;
      if (before) {
        const since = message.at !== undefined && before.at !== undefined ? message.at - before.at : null;
        if (since !== null && since < -TOO_LATE_MS) return;
        const restarted = message.n < before.n && (before.n - message.n >= RESTART || (since !== null && since > 0));
        if (message.n <= before.n && !restarted) return;
        // Another place in the song, or the page over there is a new one: what waits belongs to before.
        const moved = message.p - before.p - (since ?? arrived - heardAt) / 1000;
        if (restarted || message.playing !== before.playing || Math.abs(moved) > 2.5 || arrived - heardAt > STALE_MS) clear();
      }
      const age = arrived - at;
      const late = Number.isFinite(offset) ? age - offset : 0;
      // The clocks drift apart slowly, and a way that got longer for good must not wait for ever.
      offset = Math.min(age, offset + Math.min(1000, Math.max(0, arrived - heardAt)) * 0.002);
      jitter = Math.max(late, jitter * 0.98, 0);
      if (count > 0) interval += (Math.max(10, Math.min(200, at - queue[count - 1].at)) - interval) * 0.1;
      const target = Math.max(MIN_WAIT_MS, Math.min(MAX_WAIT_MS, interval + jitter * 1.2));
      wait += (target - wait) * 0.2;
      if (count === QUEUE) drop(1);
      const slot = queue[count] ?? { message, at };
      slot.message = message;
      slot.at = at;
      queue[count] = slot;
      count += 1;
      const first = !before || stale || before.basis !== message.basis;
      newest = message;
      heardAt = arrived;
      stale = false;
      if (first) changed();
    },
    end(why) {
      newest = null;
      reason = why;
      clear();
      changed();
    },
    read(frame, position, now) {
      if (newest && !stale && now - heardAt > STALE_MS) {
        stale = true;
        clear();
        changed();
      }
      if (!newest || stale || !count) return false;
      layOut(frame);
      const playhead = now - offset - wait;
      let due = 0;
      while (due + 1 < count && queue[due + 1].at <= playhead) due += 1;
      drop(due);
      const a = queue[0];
      const b = count > 1 ? queue[1] : a;
      const t = b.at > a.at ? Math.max(0, Math.min(1, (playhead - a.at) / (b.at - a.at))) : 0;
      blendFrames(a.message, b.message, t, frame);
      const { bd, wf, bt } = a.message;
      if (bd) spectrumFromBands(frame);
      frame.hasSpectrum = Boolean(bd);
      frame.hasStereo = false;
      if (wf && frame.waveformL !== frame.waveform) {
        frame.waveformL.set(frame.waveform);
        frame.waveformR.set(frame.waveform);
      }
      frame.beat = frame.onset = false;
      if (bt) {
        const here = Math.abs(position - a.message.p) < JUMP_S * 4;
        if (!(here && followBeats(frame, position, a.message)) && beats >= 0 && bt[0] > beats) frame.beat = true;
        if (onsets >= 0 && bt[1] > onsets) frame.onset = true;
        beats = bt[0];
        onsets = bt[1];
      }
      return true;
    },
  };
}

/** What a player says about itself, at a moment `at` (milliseconds of `now`'s clock). */
export interface Playback {
  position: number;
  duration: number;
  playing: boolean;
  rate: number;
  trackId: string | null;
  at: number;
}

/** The position of a player elsewhere, moved on by its speed until it says something new. */
export function createFollowClock(now: () => number): Clock & { set(playback: Playback | null): void } {
  let state: Playback | null = null;
  return {
    set(playback) {
      state = playback;
    },
    position() {
      if (!state || state.trackId === null) return null;
      const position = state.position + (state.playing ? (state.rate * Math.max(0, now() - state.at)) / 1000 : 0);
      return Math.max(0, state.duration > 0 ? Math.min(state.duration, position) : position);
    },
    duration: () => state?.duration ?? 0,
    playing: () => state?.playing ?? false,
    rate: () => state?.rate ?? 1,
    trackId: () => state?.trackId ?? null,
  };
}
