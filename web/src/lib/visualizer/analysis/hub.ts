/**
 * One analysis for everybody who looks: sources in, one frame per moment out. The hub runs only while somebody
 * subscribes with needs, reads its source once per frame, and follows the player's clock without ever touching it.
 */
import { createSignal, FeatureExtractor, type Signal } from "./features";
import { createFrame, sizeFrame, type AnalysisFrame, type Basis } from "./frame";
import { FrameRing } from "./ring";
import type { AnalysisNeeds, AnalysisSource, Clock, FrameSource, ResolvedNeeds, SignalSource, SourceId, WhyCode } from "./sources/types";
import { TEMPO_LOCK, TempoTracker } from "./tempo";
import { explain, type Why } from "./why";

/** Pausing: values fall to zero over this many seconds, then nothing moves. */
export const PAUSE_DECAY_S = 0.6;
/** The device's own correction, milliseconds. */
export const MAX_OFFSET_MS = 500;
/** Exact silence for this long while something plays: the sound probably doesn't reach the analysis. */
const SILENT_S = 2;
/** After a track change without a cut, a gap in the sound still counts as one for this long. */
const HANDOVER_S = 12;
/** The position may be off by this much (seconds) before it counts as a seek. */
const JUMP_S = 0.35;

export interface HubStatus {
  /** What the frame rests on now, for the sentence people see. */
  source: SourceId | null;
  basis: Basis;
  beatBasis: Basis;
  /** Why there's no live analysis, when there isn't: a sentence, and a code that travels to displays. */
  reason: string | null;
  code: WhyCode | null;
  /** Live analysis runs but has heard nothing for a while. */
  silent: boolean;
  /** How much later than analysed the picture is shown, and whether an earlier picture was asked for than possible. */
  delayMs: number;
  delayClamped: boolean;
}

export interface Subscription {
  setNeeds(needs: AnalysisNeeds): void;
  stop(): void;
}

export interface HubOptions {
  clock?: Clock;
  sources?: AnalysisSource[];
}

const SILENT_CLOCK: Clock = { position: () => null, duration: () => 0, playing: () => false, rate: () => 1, trackId: () => null };

function scaleList(list: Float32Array, k: number): void {
  for (let i = 0; i < list.length; i += 1) list[i] *= k;
}

export class AnalysisHub {
  private readonly current = createFrame();
  private readonly consumers = new Map<symbol, AnalysisNeeds>();
  private readonly extractor = new FeatureExtractor();
  private readonly tempo = new TempoTracker();
  private clock: Clock;
  private readonly sources: AnalysisSource[] = [];
  private forced: SourceId | null = null;
  private resolved: ResolvedNeeds | null = null;
  private active: AnalysisSource | null = null;
  private readonly opened = new Set<AnalysisSource>();
  private signal: Signal | null = null;
  private lastNow = Number.NaN;
  private analysedAt = -Infinity;
  /** Seconds since the last analysis. */
  private pending = 0;
  /** 1 while playing, falls to 0 after a pause. */
  private level = 0;
  private lastPosition: number | null = null;
  private silentFor = 0;
  /** The source has nothing for this moment (another song, past what was analysed). */
  private empty = false;
  private away = false;
  private gapFor = 0;
  private handover = 0;
  private probeIn = 0;
  private offsetMs = 0;
  private ring: FrameRing | null = null;
  private delayed: AnalysisFrame | null = null;
  private readonly listeners = new Set<(status: HubStatus) => void>();
  private lastStatus = "";
  private readonly unwatch: (() => void)[] = [];

  constructor(options: HubOptions = {}) {
    this.clock = options.clock ?? SILENT_CLOCK;
    for (const source of options.sources ?? []) this.addSource(source);
  }

  /** The first one that is ready wins: live, then remote, then stored. `demo` only when forced. */
  addSource(source: AnalysisSource): void {
    this.sources.push(source);
    if (source.onChange) this.unwatch.push(source.onChange(() => this.choose()));
    source.setOffset?.(this.offsetMs);
    this.choose();
  }

  setClock(clock: Clock): void {
    this.clock = clock;
    this.lastPosition = null;
  }

  /** Uses only this source (previews: the sample signal), or null for the usual order. */
  force(id: SourceId | null): void {
    if (this.forced === id) return;
    this.forced = id;
    this.reset();
    this.choose();
  }

  /** Later (positive) or earlier, −500…500 ms, on top of what the browser says about its output delay. */
  setOffset(ms: number): void {
    this.offsetMs = Math.max(-MAX_OFFSET_MS, Math.min(MAX_OFFSET_MS, Number.isFinite(ms) ? ms : 0));
    for (const source of this.sources) source.setOffset?.(this.offsetMs);
    this.ring = null;
    this.publish();
  }

  subscribe(needs: AnalysisNeeds): Subscription {
    const key = Symbol("consumer");
    this.consumers.set(key, needs);
    this.resolve();
    return {
      setNeeds: (next) => {
        if (!this.consumers.has(key)) return;
        this.consumers.set(key, next);
        this.resolve();
      },
      stop: () => {
        if (this.consumers.delete(key)) this.resolve();
      },
    };
  }

  /** What everybody needs together, or null when nobody reacts to sound. */
  get needs(): ResolvedNeeds | null {
    return this.resolved;
  }

  /** Whether something plays right now, without analysing anything. */
  get playing(): boolean {
    return this.clock.playing();
  }
  /** Where the player is now, in seconds; null = nothing loaded. */
  get position(): number | null {
    return this.clock.position();
  }

  /** Nothing changes any more: paused (or stopped) and decayed. */
  get idle(): boolean {
    return this.level === 0 && !this.clock.playing();
  }

  onStatus(listener: (status: HubStatus) => void): () => void {
    this.listeners.add(listener);
    listener(this.status());
    return () => {
      this.listeners.delete(listener);
    };
  }

  status(): HubStatus {
    const source = this.active;
    const why = this.why();
    const delay = source?.delay?.() ?? { ms: Math.max(0, this.offsetMs), clamped: this.offsetMs < 0 };
    return {
      source: source?.id ?? null,
      basis: why.basis,
      beatBasis: this.empty ? "none" : this.beatBasis(source),
      reason: why.because,
      code: why.code,
      silent: source?.id === "live" && this.silentFor > SILENT_S,
      delayMs: delay.ms,
      delayClamped: delay.clamped,
    };
  }

  /** For the sentence beside the picture: what it follows, and why that isn't the sound itself. */
  why(): Why {
    const source = this.active;
    const live = this.sources.find((s) => s.id === "live");
    const state = live?.state();
    let code: WhyCode | null = null;
    if (!this.audible()) code = this.clock.elsewhere?.() ?? "elsewhere";
    else if (this.silentFor > SILENT_S) code = "silent";
    else if (source?.id !== "live") code = state && !state.ready ? (state.code ?? "other") : null;
    return explain(source?.id ?? null, this.empty ? "none" : (source?.basis ?? "none"), code, state?.reason ?? null);
  }

  /** The frame for this moment. Every caller with the same `now` gets the same frame; it's computed once. */
  frame(now: number): AnalysisFrame {
    if (now === this.lastNow) return this.delayed ?? this.current;
    const elapsed = Number.isNaN(this.lastNow) ? 0 : Math.max(0, (now - this.lastNow) / 1000);
    this.lastNow = now;
    const dt = Math.min(0.1, elapsed);
    const frame = this.current;
    frame.onset = frame.beat = false;
    this.follow(frame, elapsed);

    const before = this.level;
    this.level = frame.playing ? Math.min(1, this.level + dt / 0.12) : Math.max(0, this.level - dt / PAUSE_DECAY_S);
    this.pulses(frame, dt);
    if (frame.playing && this.active && this.resolved) {
      this.pending += dt;
      // Two milliseconds of tolerance: a 60 Hz screen must not skip every other frame at 60 per second.
      if (now - this.analysedAt >= 1000 / this.resolved.rate - 2) {
        this.analyse(frame, now, Math.max(this.pending, 0.001), dt);
        this.analysedAt = now;
        this.pending = 0;
      } else if (this.active.kind === "signal") this.between(frame, dt);
    } else if (before > 0) this.scale(frame, this.level / before);
    if (this.level === 0 && before > 0) this.silence(frame);

    this.delayed = this.delay(frame, now);
    return this.delayed ?? frame;
  }

  dispose(): void {
    this.consumers.clear();
    this.resolve();
    for (const stop of this.unwatch.splice(0)) stop();
    this.listeners.clear();
  }

  // -------------------------------------------------------------------------------------------------------------------

  private audible(): boolean {
    return this.clock.audible?.() !== false && !this.clock.elsewhere?.();
  }

  /** Position, track and state from the player's clock; notices seeks and track changes. */
  private follow(frame: AnalysisFrame, elapsed: number): void {
    const position = this.clock.position();
    const trackId = this.clock.trackId();
    const playing = this.clock.playing() && position !== null;
    frame.duration = this.clock.duration() || 0;
    frame.rate = this.clock.rate() || 1;
    const away = !this.audible();
    if (away !== this.away) {
      // The same song went on elsewhere, or came back.
      this.away = away;
      this.choose();
    }
    if (trackId !== frame.trackId) {
      const handedOver = frame.trackId !== null && frame.playing && playing;
      frame.trackId = trackId;
      frame.section = null;
      if (handedOver) {
        // A crossfade changes the track while the old song still sounds: go on, and let the new one win.
        this.extractor.soften();
        this.tempo.soften();
        this.handover = HANDOVER_S;
        this.gapFor = 0;
      } else this.reset();
      this.choose();
    } else if (position !== null && this.lastPosition !== null) {
      const expected = this.lastPosition + (frame.playing ? elapsed * frame.rate : 0);
      if (Math.abs(position - expected) > JUMP_S) this.reset();
    }
    this.lastPosition = position;
    frame.position = position ?? 0;
    frame.playing = playing;
  }

  /** A seek or a cut: what was heard before says nothing about now. */
  private reset(): void {
    this.extractor.reset();
    this.tempo.reset();
    this.handover = 0;
    // Where nothing arrived before the seek nothing will arrive after it: the stored analysis stays until `probe` hears something.
    if (this.silentFor <= SILENT_S) this.silentFor = 0;
    this.gapFor = 0;
    const frame = this.current;
    frame.bpm = null;
    frame.bpmConfidence = 0;
    frame.beatPhase = 0;
    frame.beatPulse = 0;
    frame.onsetPulse = 0;
  }

  /** `dt`: since the last analysis; `step`: since the last frame. */
  private analyse(frame: AnalysisFrame, now: number, dt: number, step: number): void {
    const source = this.active!;
    let ok: boolean;
    try {
      ok = source.kind === "signal" ? this.fromSignal(source, frame, dt, step) : this.fromFrame(source, frame, now, dt);
    } catch {
      ok = false;
    }
    if (this.empty === ok) {
      this.empty = !ok;
      this.publish();
    }
    frame.basis = ok ? source.basis : "none";
    frame.beatBasis = ok ? this.beatBasis(source) : "none";
    if (!ok) this.scale(frame, Math.exp(-dt / 0.2));
    else if (this.level < 1) this.scale(frame, this.level);
    frame.seq += 1;
    if (source.id === "stored") this.probe(dt);
  }

  private beatBasis(source: AnalysisSource | null): Basis {
    if (!source) return "none";
    if (source.kind === "frame") return source.beatBasis;
    return source.basis === "simulated" ? "simulated" : "estimated";
  }

  private fromSignal(source: SignalSource, frame: AnalysisFrame, dt: number, step: number): boolean {
    const signal = this.signal;
    if (!signal || !source.read(signal, frame.position)) return false;
    this.extractor.process(signal, frame, dt);
    if (this.resolved!.tempo) {
      this.tempo.beat = false;
      if (signal.onsetDb) this.tempo.push(signal.onsetDb, signal.onsetDb, signal.sampleRate, dt);
      else this.tempo.push(signal.dbL, signal.dbR, signal.sampleRate, dt);
      frame.flux = this.tempo.flux;
      if (this.tempo.onset) this.strikeOnset(frame);
      this.advance(frame, step);
    }
    this.listenForGaps(frame, dt);
    return true;
  }

  private fromFrame(source: FrameSource, frame: AnalysisFrame, now: number, dt: number): boolean {
    const ok = source.read(frame, frame.position, now, dt);
    if (ok && frame.onset) this.strikeOnset(frame);
    if (ok && frame.beat) this.strikeBeat(frame);
    return ok;
  }

  /** Frames between two analyses: only the beat's phase moves. */
  private between(frame: AnalysisFrame, dt: number): void {
    if (!this.resolved!.tempo) return;
    this.tempo.beat = false;
    this.advance(frame, dt);
  }

  private advance(frame: AnalysisFrame, dt: number): void {
    this.tempo.advance(dt);
    const { bpm, confidence, phase, beat } = this.tempo;
    frame.bpm = bpm;
    frame.bpmConfidence = confidence;
    frame.beatPhase = confidence >= TEMPO_LOCK ? phase : 0;
    if (beat) this.strikeBeat(frame);
  }

  private strikeBeat(frame: AnalysisFrame): void {
    frame.beat = true;
    frame.beats += 1;
    frame.beatPulse = 1;
  }

  private strikeOnset(frame: AnalysisFrame): void {
    frame.onset = true;
    frame.onsets += 1;
    frame.onsetPulse = 1;
  }

  private pulses(frame: AnalysisFrame, dt: number): void {
    frame.beatPulse = frame.beatPulse < 0.002 ? 0 : frame.beatPulse * Math.exp(-dt / 0.2);
    frame.onsetPulse = frame.onsetPulse < 0.002 ? 0 : frame.onsetPulse * Math.exp(-dt / 0.1);
  }

  private listenForGaps(frame: AnalysisFrame, dt: number): void {
    const wasSilent = this.silentFor > SILENT_S;
    this.silentFor = frame.peak < 1e-5 ? this.silentFor + dt : 0;
    if (this.handover > 0) {
      this.handover -= dt;
      this.gapFor = frame.rms < 5e-4 ? this.gapFor + dt : 0;
      if (this.gapFor > 0.06) this.reset();
    }
    if (this.silentFor > SILENT_S !== wasSilent) this.choose();
  }

  /** While the stored analysis stands in for a silent live one: is there sound again? */
  private probe(dt: number): void {
    if (this.silentFor <= SILENT_S) return;
    this.probeIn -= dt;
    if (this.probeIn > 0) return;
    this.probeIn = 0.5;
    const live = this.sources.find((s) => s.id === "live");
    if (live?.kind !== "signal" || !this.signal || !live.state().ready || !live.read(this.signal, this.lastPosition ?? 0)) return;
    for (let i = this.signal.fftSize - 512; i < this.signal.fftSize; i += 1)
      if (Math.abs(this.signal.timeL[i]) > 1e-4) {
        this.silentFor = 0;
        this.choose();
        return;
      }
  }

  private scale(frame: AnalysisFrame, k: number): void {
    scaleList(frame.spectrum, k);
    scaleList(frame.waveform, k);
    scaleList(frame.bands, k);
    if (frame.spectrumL !== frame.spectrum) {
      scaleList(frame.spectrumL, k);
      scaleList(frame.spectrumR, k);
    }
    if (frame.waveformL !== frame.waveform) {
      scaleList(frame.waveformL, k);
      scaleList(frame.waveformR, k);
    }
    frame.bass *= k;
    frame.mid *= k;
    frame.treble *= k;
    frame.bassRaw *= k;
    frame.midRaw *= k;
    frame.trebleRaw *= k;
    frame.rms *= k;
    frame.peak *= k;
    frame.energy *= k;
    frame.flux *= k;
    frame.width *= k;
    frame.balance *= k;
  }

  private silence(frame: AnalysisFrame): void {
    this.scale(frame, 0);
    frame.beatPulse = frame.onsetPulse = 0;
    frame.loudness = null;
  }

  /** Positive offsets of sources that can't delay themselves. */
  private delay(frame: AnalysisFrame, now: number): AnalysisFrame | null {
    if (this.offsetMs <= 0 || !this.active || this.active.setOffset || !this.resolved) return null;
    this.ring ??= new FrameRing(Math.ceil((MAX_OFFSET_MS / 1000) * 75), frame.bins * 2, frame.spectrumL !== frame.spectrum);
    this.ring.push(frame, now);
    return this.ring.at(now, this.offsetMs);
  }

  private resolve(): void {
    let any = false;
    const next: ResolvedNeeds = { fftSize: 0, stereo: false, tempo: false, rate: 0, smoothing: 0 };
    for (const needs of this.consumers.values()) {
      if (!(needs.spectrum || needs.waveform || needs.stereo || needs.tempo || needs.levels)) continue;
      any = true;
      next.fftSize = Math.max(next.fftSize, needs.fftSize ?? 2048);
      next.rate = Math.max(next.rate, needs.rate ?? 60);
      next.smoothing = Math.max(next.smoothing, needs.smoothing ?? 1);
      next.stereo ||= needs.stereo === true;
      next.tempo ||= needs.tempo === true;
    }
    next.fftSize = Math.max(512, Math.min(16_384, 2 ** Math.round(Math.log2(next.fftSize || 2048))));
    next.rate = Math.max(5, Math.min(240, next.rate));
    next.smoothing = Math.max(0.2, Math.min(5, next.smoothing || 1));
    this.extractor.smoothing = next.smoothing;
    const old = this.resolved;
    if (any && old && old.fftSize === next.fftSize && old.stereo === next.stereo && old.tempo === next.tempo) {
      old.rate = next.rate;
      old.smoothing = next.smoothing;
      return;
    }
    this.resolved = any ? next : null;
    this.ring = null;
    if (this.resolved) {
      sizeFrame(this.current, next.fftSize, next.stereo);
      this.signal = null;
      for (const source of this.opened) source.open(next);
    }
    this.choose();
  }

  /** Picks the source, connects it, lets go of the others. */
  private choose(): void {
    const wanted = this.resolved ? this.pick() : null;
    const live = this.sources.find((s) => s.id === "live") ?? null;
    // A live source that only hears silence stays connected, to notice when there is sound again.
    const waiting = wanted?.id === "stored" && live?.state().ready && this.audible() ? live : null;
    for (const source of [...this.opened])
      if (source !== wanted && source !== waiting) {
        this.opened.delete(source);
        source.close();
      }
    for (const source of [wanted, waiting])
      if (source && !this.opened.has(source)) {
        this.opened.add(source);
        source.open(this.resolved!);
      }
    // It said it could, and couldn't: take the next best.
    if (wanted && !wanted.state().ready) return this.choose();
    if (wanted !== this.active) {
      if (this.active !== null) this.tempo.reset();
      this.active = wanted;
      this.empty = false;
      this.signal = null;
      this.ring = null;
    }
    if (this.resolved && !this.signal) {
      const source = wanted?.kind === "signal" ? wanted : waiting?.kind === "signal" ? waiting : null;
      if (source) this.signal = createSignal(this.resolved.fftSize, this.resolved.stereo, source.sampleRate, source.onsetSize(this.resolved));
    }
    this.publish();
  }

  private pick(): AnalysisSource | null {
    if (this.forced) return this.sources.find((s) => s.id === this.forced) ?? null;
    const usable = this.sources.filter((s) => s.id !== "demo" && s.state().ready);
    const stored = usable.find((s) => s.id === "stored") ?? null;
    const live = usable.find((s) => s.id === "live");
    if (live && this.audible() && !(stored && this.silentFor > SILENT_S)) return live;
    return usable.find((s) => s.id === "remote") ?? stored;
  }

  private publish(): void {
    if (!this.listeners.size) return;
    const status = this.status();
    const key = JSON.stringify(status);
    if (key === this.lastStatus) return;
    this.lastStatus = key;
    for (const listener of [...this.listeners]) {
      try {
        listener(status);
      } catch {
        // a listener's problem
      }
    }
  }
}
