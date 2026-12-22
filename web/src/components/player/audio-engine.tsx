"use client";

import { useEffect, useRef } from "react";
import { toast } from "sonner";
import { playbackApi, tracksApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { skipToast, type SkipReason } from "@/lib/storage/availability";
import {
  availabilityFromError,
  decideRecovery,
  denialFromError,
  denialToast,
  isProxied,
  preloadAllowed as serverAllowsPreload,
  rememberStreamLimits,
  shouldInvestigate,
  streamTrackId,
  withProxy,
  type Denial,
} from "@/lib/player/stream-recovery";
import { endedWithoutPlaying } from "@/lib/player/ended";
import { ListeningReporter } from "@/lib/player/listening-reporter";
import { mediaErrorCode, PlayDiagnostics } from "@/lib/player/play-diagnostics";
import {
  cutOffPlays,
  onReportingAccount,
  playingOffline,
  playOutbox,
  reportClient,
  reportVersion,
  richReports,
  setActiveReporter,
  setReportingSession,
  watchConnection,
} from "@/lib/player/play-reporting";
import {
  registerMediaSessionHandlers,
  setMediaMetadata,
  setMediaPlaybackState,
  setMediaPositionState,
} from "@/lib/player/media-session";
import {
  connectionMetered,
  crossfadeStartAt,
  currentConnection,
  normalizationGain,
  playableFormats,
  preloadAllowed,
  preloadLeadSeconds,
  readPlaybackPrefs,
  releaseMedia,
  shouldCrossfade,
  usesSoundProcessing,
  webAudioStopsInBackground,
  streamUrlWith,
  AUTOPLAY_BLOCKED_EVENT,
  type PlaybackPrefs,
  type StreamPurpose,
} from "@/lib/player/sound";
import type { QueueEntry } from "@/lib/player/types";
import { displayTimes, spanEnded, spanOf, toSourceTime, type Span } from "@/lib/player/segment";
import { setAnalysisSource } from "@/lib/player/analysis-tap";
import { setSpectrumSource } from "@/lib/player/spectrum";
import { dbToGain, planDeckEq } from "@/lib/player/eq";
import { EqStage, engineSampleRate, GLIDE_S, setEngineSampleRate } from "@/lib/player/eq-graph";
import { requestTrackEqs, resetTrackEqs, setTrackEqEnabled, trackEqFor, useTrackEqStore } from "@/lib/player/track-eq";
import { routeToOutput, useOutputDevice } from "@/lib/player/output-device";
import { useAuth } from "@/lib/auth/auth-provider";
import { selectCanNext, selectCurrentEntry, usePlayerStore, type PlayerData } from "@/stores/player-store";
import { setPositionReader } from "@/lib/player/position";
import { setVideoEngine, type FadeShape, type VideoOutput, type VideoOwner } from "@/lib/player/video-bridge";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { useConnectStore } from "@/stores/connect-store";

import { useUiStore } from "@/stores/ui-store";
import { deviceWords, inDesktopApp } from "@/lib/desktop/bridge";

const SEEK_OFFSET_SECONDS = 10;
const SLEEP_FADE_SECONDS = 5;

const LOAD_ERROR = "This track couldn’t be loaded. The file may be missing or unreadable.";
const TRANSCODE_ERROR = "Your browser can’t play this file’s format and the server couldn’t transcode it (FFmpeg may be missing on the server).";
const DECODE_ERROR = "Your browser can’t decode this file’s format.";

/** Something the engine fades: a deck, or a music video's sound (Phase 32). */
interface Fadable {
  /** 0–1 crossfade/sleep level. */
  fade: number;
  fadeTimer: number | null;
}

interface Deck extends Fadable {
  el: HTMLAudioElement;
  /** Queue entry loaded in this deck. */
  uid: string | null;
  source: MediaElementAudioSourceNode | null;
  gain: GainNode | null;
  /** Normalization gain for the loaded track. */
  norm: number;
  /** Phase 20: the span of the source file this deck plays (a part of a compilation), in seconds. */
  span: Span | null;
  /** Set when the engine pauses a deck at the end of a span, so the pause isn't taken as the listener's. */
  spanStop: boolean;
  /** The furthest position (seconds) this deck reached while playing its current source. Some browsers report
   *  currentTime 0 when an Ogg/Opus file ends, so "ended" can't be judged by currentTime alone. */
  reached: number;
  /** The current source has played (a "playing" event since it was loaded). */
  played: boolean;
  /** Phase 31: the source carries `proxy=1` (a direct stream from storage failed, so it plays through Sonara). */
  proxy: boolean;
  /** Phase 31: recoveries made for the entry in this deck (see lib/player/stream-recovery). */
  recoveries: number;
  /** Phase 31: a failed stream is being looked into; errors meanwhile wait for that. */
  recovering: boolean;
  /** Phase 32: the track loaded in this deck, whose own EQ (if any) this deck plays. */
  trackId: string | null;
  /** Phase 32: this deck's equalizer: the default EQ, then the song's own, then auto gain's trim. */
  eqDefault: EqStage | null;
  eqSong: EqStage | null;
  trim: GainNode | null;
}

/** The entry that plays after the current one ends (null for repeat-one or the end of the queue). */
function nextEntry(state: PlayerData): QueueEntry | null {
  const { queue, index, repeat } = state;
  if (index < 0 || repeat === "one") return null;
  if (index < queue.length - 1) return queue[index + 1];
  if (repeat === "all" && queue.length > 1) return queue[0];
  return null;
}

/** Mirrors preferences.playback into the playback settings store, detects playable codecs and says who plays. */
function PlaybackSettingsSync() {
  const { preferences, user, features } = useAuth();
  const userId = user?.id ?? null;
  const version = features?.playback_events ?? 1;
  useEffect(() => {
    setReportingSession({ account: userId, version, client: inDesktopApp() ? "desktop" : "web" });
  }, [userId, version]);
  useEffect(() => watchConnection(), []);
  useEffect(() => {
    // Songs' own EQs belong to the person signed in: forget them when someone else signs in.
    resetTrackEqs();
    setTrackEqEnabled(userId !== null);
  }, [userId]);
  useEffect(() => {
    if (typeof document === "undefined") return;
    const probe = document.createElement("audio");
    usePlaybackSettings.getState().setFormats(playableFormats((mime) => probe.canPlayType(mime)));
  }, []);
  useEffect(() => {
    if (preferences && !usePlaybackSettings.getState().dirty) usePlaybackSettings.getState().setPrefs(readPlaybackPrefs(preferences.preferences));
  }, [preferences]);
  return null;
}

/**
 * Owns playback for the whole app with two <audio> decks: the next track is
 * preloaded on the idle deck so it starts without a gap, and the decks
 * overlap for crossfades. Once the listener has interacted, both decks are
 * routed through Web Audio for normalization gain and the equalizer: each deck
 * has its own chain (the default EQ, then the song's own EQ, then auto gain's
 * trim), so a crossfade keeps each song's sound.
 * State flows store → decks through subscriptions; deck events flow back
 * into the store and into listening reports.
 */
/** A play that begins this close to a song's start (seconds) began at its start: see the "playing" handler. */
const FROM_THE_START_S = 0.25;

export function AudioEngine() {
  const aRef = useRef<HTMLAudioElement>(null);
  const bRef = useRef<HTMLAudioElement>(null);

  useEffect(() => {
    void usePlayerStore.persist.rehydrate();
    void useUiStore.persist.rehydrate();
    void useOutputDevice.persist.rehydrate();
  }, []);

  useEffect(() => {
    if (!aRef.current || !bRef.current) return;
    const decks: [Deck, Deck] = [aRef.current, bRef.current].map((el) => ({ el, uid: null, source: null, gain: null, norm: 1, fade: 1, fadeTimer: null, span: null, spanStop: false, reached: 0, played: false, proxy: false, recoveries: 0, recovering: false, trackId: null, eqDefault: null, eqSong: null, trim: null })) as [Deck, Deck];
    let active = 0;
    const deck = () => decks[active];
    const idle = () => decks[1 - active];

    // Each deck: source → gain (normalization × fade) → eqDefault → eqSong → trim → bus. Then bus → master (volume)
    // → output, and bus → analyser (the spectrum for custom components).
    const graph: { ctx: AudioContext | null; bus: GainNode | null; master: GainNode | null; attached: boolean } = { ctx: null, bus: null, master: null, attached: false };
    const store = () => usePlayerStore.getState();
    const settings = () => usePlaybackSettings.getState();
    /** Position and length as the listener sees them: within the span for a part of a compilation. */
    const times = (d: Deck) => displayTimes(d.el.currentTime, Number.isFinite(d.el.duration) ? d.el.duration : Number.NaN, d.span);

    // Plays go through the outbox: what can't be sent now waits there (Phase 43).
    const reporter = new ListeningReporter({
      send: (body, options) => playOutbox.deliver(body, options),
      version: reportVersion,
      memory: cutOffPlays,
      describe: () => ({ client: reportClient(), device_id: useConnectStore.getState().deviceId, offline: playingOffline(), shuffle: store().shuffle, repeat_mode: store().repeat }),
    });
    const diagnostics = new PlayDiagnostics({
      send: (body, options) => playbackApi.diagnostics(body, options),
      describe: () => (richReports() ? { client: reportClient(), delivery: playingOffline() ? "offline" : "stream" } : null),
    });
    const unsubscribeAccount = onReportingAccount(() => diagnostics.reset());
    let reportingUid: string | null = null;
    let currentUid: string | null = null;
    let pendingSeek: number | null = null;
    let transitioning = false;
    /** Phase 31: tracks skipped in a row because they couldn't be read (stops a queue of only unreadable tracks). */
    let consecutiveSkips = 0;

    // ----- Phase 32: a music video's sound, and the video that owns playback -----
    /** The video's sound, levelled like a deck: through the graph (EQ, normalization, volume, the output device) when
     *  it runs, otherwise with the element's own volume or the embedded player's. `held` keeps it muted. */
    const video: Fadable & { out: VideoOutput | null; source: MediaElementAudioSourceNode | null; gain: GainNode | null; norm: number; held: boolean } = {
      out: null,
      source: null,
      gain: null,
      norm: 1,
      fade: 0,
      fadeTimer: null,
      held: true,
    };
    /** Set once a video took over from the song: the song's deck stays paused, and play/pause, seeks and the position
     *  belong to the video until it hands back (or the track changes). */
    let videoOwner: VideoOwner | null = null;

    // ----- output device -----
    // Until an output is chosen, the sound goes to the default one and nothing needs routing.
    let outputChosen = false;
    const applyOutput = () => {
      const { deviceId } = useOutputDevice.getState();
      if (deviceId === null && !outputChosen) return;
      outputChosen = true;
      void routeToOutput([graph.ctx, ...decks.map((d) => d.el), video.out?.element], deviceId);
    };

    // ----- levels, EQ and speed -----
    const applyLevels = () => {
      const { volume, muted } = store();
      for (const d of decks) {
        const level = d.norm * d.fade;
        if (graph.attached && d.gain) {
          d.el.volume = 1;
          d.el.muted = false;
          d.gain.gain.value = level;
        } else {
          d.el.volume = Math.min(1, Math.max(0, volume * Math.min(1, level)));
          d.el.muted = muted;
        }
      }
      if (video.out) {
        const level = video.norm * video.fade;
        // Through the graph the master gain applies the volume and mute, as for the decks.
        if (video.gain) video.gain.gain.value = level;
        else video.out.setVolume(Math.min(1, Math.max(0, volume * Math.min(1, level))));
        video.out.setMuted(video.held || muted);
      }
      if (graph.master) graph.master.gain.value = muted ? 0 : volume;
    };
    /**
     * Phase 32: the equalizer a deck plays for its song: the default EQ, the song's own EQ instead of it, or both in
     * series; off bypasses both. The plan is on the deck element (data-eq-mode, -track, -trim) for tests.
     */
    const applyDeckEq = (d: Deck, smooth = true) => {
      const song = trackEqFor(d.trackId);
      const plan = planDeckEq(settings().prefs.eq, song, graph.ctx?.sampleRate ?? engineSampleRate());
      d.el.dataset.eqMode = d.trackId ? plan.mode : "none";
      d.el.dataset.eqTrack = d.trackId ?? "";
      d.el.dataset.eqTrim = String(plan.trimDb);
      if (!d.eqDefault || !d.eqSong || !d.trim || !graph.ctx) return;
      d.eqDefault.setChain(plan.defaultChain, smooth);
      d.eqSong.setChain(plan.songChain, smooth);
      if (smooth && graph.ctx.state === "running") d.trim.gain.setTargetAtTime(dbToGain(plan.trimDb), graph.ctx.currentTime, GLIDE_S);
      else {
        d.trim.gain.cancelScheduledValues(0);
        d.trim.gain.value = dbToGain(plan.trimDb);
      }
    };
    const applyEq = () => {
      for (const d of decks) applyDeckEq(d);
    };
    const applySpeed = (prefs: PlaybackPrefs) => {
      const speed = settings().speedOverride ?? prefs.speed;
      for (const d of decks) {
        const el = d.el as HTMLAudioElement & { preservesPitch?: boolean; webkitPreservesPitch?: boolean };
        el.preservesPitch = true;
        el.webkitPreservesPitch = true;
        el.defaultPlaybackRate = speed;
        el.playbackRate = speed;
      }
    };
    const normFor = (entry: QueueEntry | null) => {
      const { prefs } = settings();
      return entry ? normalizationGain(entry.track.loudness, prefs.normalization, store().context?.type, prefs.preamp_db) : 1;
    };
    const refreshNorms = () => {
      const { queue } = store();
      for (const d of decks) d.norm = normFor(queue.find((e) => e.uid === d.uid) ?? null);
      // A video plays the current song, so the song's normalization keeps the level steady at the handoff.
      if (video.out) video.norm = normFor(selectCurrentEntry(store()));
      applyLevels();
    };

    /**
     * Builds the Web Audio graph on the first user-initiated play; decks are attached once the context runs. Not on
     * iPhone and iPad unless chosen there: iOS stops Web Audio when the browser leaves the screen, so the music would
     * stop on another app or the lock screen; plain media elements keep playing.
     */
    const ensureGraph = () => {
      if (graph.ctx || typeof window === "undefined" || !("AudioContext" in window) || !usesSoundProcessing()) return;
      try {
        const ctx = new AudioContext();
        graph.ctx = ctx;
        setEngineSampleRate(ctx.sampleRate);
        const bus = ctx.createGain();
        graph.bus = bus;
        graph.master = ctx.createGain();
        bus.connect(graph.master);
        graph.master.connect(ctx.destination);
        for (const d of decks) {
          d.eqDefault = new EqStage(ctx);
          d.eqSong = new EqStage(ctx);
          d.trim = ctx.createGain();
          d.eqDefault.output.connect(d.eqSong.input);
          d.eqSong.output.connect(d.trim);
          d.trim.connect(bus);
          applyDeckEq(d, false);
        }
        applyOutput();
        // Custom components with audio.spectrum read the music after the EQ (before volume, so muting
        // or a quiet volume doesn't flatten the bars). The analyser is a dead end: it doesn't feed the output.
        let analyser: AnalyserNode | null = null;
        try {
          analyser = ctx.createAnalyser();
          analyser.fftSize = 2048;
          analyser.smoothingTimeConstant = 0.6;
          bus.connect(analyser);
        } catch {
          analyser = null;
          setSpectrumSource(null, `The audio engine couldn’t create an analyser in ${deviceWords(inDesktopApp()).software}, so components get no spectrum.`);
        }
        const attach = () => {
          if (graph.attached || ctx.state !== "running") return;
          for (const d of decks) {
            d.source = ctx.createMediaElementSource(d.el);
            d.gain = ctx.createGain();
            d.source.connect(d.gain);
            if (d.eqDefault) d.gain.connect(d.eqDefault.input);
          }
          graph.attached = true;
          // Only now does the music flow through the graph: until then the analyser would only hear silence.
          if (analyser) setSpectrumSource(analyser);
          setAnalysisSource({ context: ctx, node: bus });
          applyLevels();
        };
        if (ctx.state === "running") attach();
        else void ctx.resume().then(attach, () => undefined);
      } catch {
        graph.ctx = null; // Web Audio unavailable: plain playback still works.
        setSpectrumSource(null, `Web Audio couldn’t start in ${deviceWords(inDesktopApp()).software}, so components get no spectrum.`);
        setAnalysisSource(null, `Web Audio couldn’t start in ${deviceWords(inDesktopApp()).software}.`);
      }
    };

    const stopFade = (d: Fadable) => {
      if (d.fadeTimer !== null) window.clearInterval(d.fadeTimer);
      d.fadeTimer = null;
    };
    const fadeTo = (d: Fadable, target: number, seconds: number, done?: () => void, shape?: FadeShape) => {
      stopFade(d);
      const start = d.fade;
      const steps = Math.max(1, Math.round((seconds * 1000) / 50));
      let step = 0;
      d.fadeTimer = window.setInterval(() => {
        step += 1;
        d.fade = start + (target - start) * (shape ? shape(step / steps) : step / steps);
        applyLevels();
        if (step >= steps) {
          stopFade(d);
          done?.();
        }
      }, 50);
    };

    // ----- loading -----
    const urlFor = (entry: QueueEntry, proxy = false, purpose?: StreamPurpose) => {
      // Phase 36: `metered=` lets the "automatic" playback mode stream at data saver on a metered connection.
      const url = streamUrlWith(entry.track.segment?.source_stream_url ?? entry.track.stream_url, {
        formats: settings().formats,
        deviceId: useConnectStore.getState().deviceId,
        purpose,
        metered: connectionMetered(currentConnection()),
      });
      return proxy ? withProxy(url) : url;
    };
    /**
     * Loads an entry. `retry` reloads the same entry after a failed stream (keeping its recovery count). `purpose`
     * marks a load that buffers ahead (`prefetch`); the deck keeps that URL when its track comes up.
     */
    const load = (d: Deck, entry: QueueEntry, fade: number, retry?: { proxy: boolean }, purpose?: StreamPurpose) => {
      stopFade(d);
      if (retry && d.uid === entry.uid) d.proxy = retry.proxy;
      else {
        d.proxy = false;
        d.recoveries = 0;
      }
      d.recovering = false;
      d.uid = entry.uid;
      if (d.trackId !== entry.track.id) {
        d.trackId = entry.track.id;
        requestTrackEqs([entry.track.id]);
        applyDeckEq(d);
      }
      d.span = spanOf(entry.track.segment);
      d.spanStop = false;
      d.reached = 0;
      d.played = false;
      d.norm = normFor(entry);
      d.fade = fade;
      d.el.src = urlFor(entry, d.proxy, purpose);
      d.el.preload = "auto";
      d.el.load();
      applySpeed(settings().prefs);
      setPositionReader(() => (videoOwner ? videoOwner.position() : times(deck()).position));
      applyLevels();
    };
    const unload = (d: Deck) => {
      stopFade(d);
      d.uid = null;
      d.played = false;
      d.trackId = null;
      applyDeckEq(d);
      d.span = null;
      d.proxy = false;
      d.recoveries = 0;
      d.recovering = false;
      releaseMedia(d.el);
    };
    /**
     * Phase 34: the deck the player just moved away from (a switch to the buffered deck, the end of a crossfade).
     * Pausing alone lets the browser keep buffering the abandoned track; dropping the source stops that transfer.
     * The deck's song and EQ stay (a video fading out may still sound through its chain); its events are ignored
     * because it isn't the playing deck.
     */
    const release = (d: Deck) => {
      stopFade(d);
      d.uid = null;
      d.played = false;
      d.fade = 1;
      d.span = null;
      d.recovering = false;
      releaseMedia(d.el);
    };

    const playSafely = (d: Deck) => {
      if (d === deck() && !d.played && d.el.readyState < 3) diagnostics.asked();
      ensureGraph();
      // iOS 17+: a media app's audio session (keeps playing with the ringer switch on silent and in the background).
      const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession;
      if (session && webAudioStopsInBackground() && session.type !== "playback") {
        try {
          session.type = "playback";
        } catch {
          // older WebKit: the default session
        }
      }
      if (graph.ctx?.state === "suspended") void graph.ctx.resume();
      if (store().status === "error" && d === deck()) {
        // Retrying a track that failed: start from a fresh load, so a file that can't be decoded
        // fails the same way again instead of sitting at 0:00 looking like it plays.
        store().setStatus("loading");
        d.el.load();
      }
      const promise = d.el.play();
      if (promise) {
        promise.catch((error: unknown) => {
          if (d !== deck()) return;
          if (error instanceof DOMException && error.name === "AbortError") return;
          // No playable source: the element's error event handles it (a fallback reload, a skip or the error
          // message); stopping here would leave a recovered stream loaded but paused.
          if (error instanceof DOMException && error.name === "NotSupportedError") return;
          store().setPlaying(false);
          diagnostics.stopped();
          if (error instanceof DOMException && error.name === "NotAllowedError") {
            // The browser wants a click first (e.g. playback handed over from another device).
            window.dispatchEvent(new Event(AUTOPLAY_BLOCKED_EVENT));
            return;
          }
          store().setStatus("error", "This track could not be played.");
        });
      }
    };

    /** The play is over. `cutOff`: here, but it may go on after a reload or on another device. */
    const finishReport = (options: { keepalive?: boolean; cutOff?: boolean } = {}) => {
      reporter.finish(options);
      diagnostics.finish(options);
      reportingUid = null;
    };
    const reporting = () => reportingUid !== null && reportingUid === currentUid;
    setActiveReporter(reporter, () => finishReport({ cutOff: true }));

    /** Phase 34: whether buffering ahead is allowed now (the listener's setting and the connection). */
    const mayPreload = () => preloadAllowed(settings().prefs.preload_next, currentConnection());
    /** Buffers the next entry on the idle deck once the current track nears its end. */
    const maybePreload = (force = false) => {
      const state = store();
      const next = nextEntry(state);
      const d = deck();
      // Phase 34: the preload setting and the connection allow it, and the server didn't say not to load ahead (an
      // allowance or a protective action turned prefetching off).
      if (!next || transitioning || !mayPreload() || !serverAllowsPreload()) return;
      const shown = times(d);
      const remaining = (Number.isFinite(shown.duration) ? shown.duration : Infinity) - shown.position;
      if (!force && remaining > preloadLeadSeconds(settings().prefs.crossfade_s)) return;
      if (idle().uid !== next.uid) load(idle(), next, 0, undefined, "prefetch");
    };

    // ----- store → decks -----
    const sync = (state = store(), previous?: PlayerData) => {
      if (!previous || state.volume !== previous.volume || state.muted !== previous.muted) applyLevels();
      if (previous && state.context !== previous.context) refreshNorms();
      const entry = selectCurrentEntry(state);

      if ((entry?.uid ?? null) !== currentUid) {
        // Phase 32: another track. A video that owned playback gives up; the new song plays on its deck as usual.
        if (videoOwner) {
          const owner = videoOwner;
          videoOwner = null;
          owner.released();
        }
        // Phase 32: the song's own EQ and the next one's, fetched ahead in one request.
        if (entry) requestTrackEqs([entry.track.id, nextEntry(state)?.track.id]);
        finishReport();
        currentUid = entry?.uid ?? null;
        setMediaMetadata(entry?.track ?? null);
        if (!entry) {
          pendingSeek = null;
          // A fade ends with its decks; the next song starts without one under way.
          reporter.endFade();
          transitioning = false;
          unload(decks[0]);
          unload(decks[1]);
          setMediaPlaybackState("none");
          return;
        }
        if (deck().uid !== entry.uid) {
          const old = deck();
          if (idle().uid === entry.uid) {
            // Preloaded (gapless or a skip to the next track): just switch decks.
            active = 1 - active;
            stopFade(deck());
            deck().fade = 1;
            // Back to the song that was fading out: it never stopped, so its play goes on (and no "playing" event comes).
            if (reporter.resumeFade(entry.track.id, times(deck()).position)) reportingUid = entry.uid;
          } else {
            load(deck(), entry, 1);
          }
          if (old !== deck()) {
            // Phase 34: the track left behind stops downloading. A crossfade into it (going back mid-fade) is over:
            // switching stopped its fade-out, whose end would have cleared `transitioning`.
            release(old);
            transitioning = false;
          }
          pendingSeek = state.seekRequest && state.seekRequest.time > 0 ? state.seekRequest.time : null;
          if (pendingSeek !== null && deck().el.readyState > 0) {
            deck().el.currentTime = toSourceTime(pendingSeek, deck().span);
            pendingSeek = null;
          }
          applyLevels();
        }
        // Phase 34: a buffered track that no longer comes next (a jump elsewhere in the queue) stops downloading.
        const upcoming = nextEntry(state);
        if (idle().uid && idle().uid !== upcoming?.uid && !transitioning) unload(idle());
        if (state.isPlaying) playSafely(deck());
        return;
      }

      const jumped = Boolean(previous && state.seekRequest && state.seekRequest !== previous.seekRequest);
      const stopped = Boolean(previous?.isPlaying) && !state.isPlaying;
      if (jumped && stopped && state.seekRequest?.time === 0) finishReport(); // "next" on the last song: it's over
      else if (reporting()) {
        if (jumped) {
          reporter.seek();
          diagnostics.stopped();
        }
        if (stopped && videoOwner) reporter.pause();
      }
      // While a video owns playback, seeks and play/pause are the video's (lib/videos/handoff).
      if (state.seekRequest && state.seekRequest !== previous?.seekRequest && !videoOwner) {
        try {
          deck().el.currentTime = toSourceTime(state.seekRequest.time, deck().span);
        } catch {
          // Not seekable yet.
        }
      }
      if (entry && !videoOwner) {
        // A deck that is recovering from a failed stream starts again once its new source is loaded; playing the
        // failed source now would only make the browser fetch it again. A deck whose song has ended is left to the
        // "ended" handler: the browser sends a last timeupdate (which changes the store) before that event, and
        // playing here would start the finished song over next to the next one (see advance).
        if (state.isPlaying && deck().el.paused && !deck().el.ended && !deck().recovering) playSafely(deck());
        else if (!state.isPlaying && !deck().el.paused) {
          deck().el.pause();
          // A fading-out deck stops with the pause.
          if (idle().fadeTimer !== null || !idle().el.paused) idle().el.pause();
        }
      }
      if (previous && (state.queue !== previous.queue || state.repeat !== previous.repeat)) {
        // The upcoming track changed: drop a stale preload.
        const next = nextEntry(state);
        requestTrackEqs([next?.track.id]);
        if (idle().uid && idle().uid !== next?.uid && !transitioning) unload(idle());
      }
    };

    // ----- transitions -----
    const startCrossfade = (next: QueueEntry, seconds: number) => {
      const old = deck();
      const incoming = idle();
      transitioning = true;
      // The end of the old song sounds under the next one: its play is told when that's over.
      if (reporting()) reporter.fade(times(old).position);
      finishReport();
      active = 1 - active;
      currentUid = next.uid;
      setMediaMetadata(next.track);
      incoming.fade = 0;
      applyLevels();
      playSafely(incoming);
      store().handleEnded();
      fadeTo(incoming, 1, seconds);
      fadeTo(old, 0, seconds, () => {
        reporter.fadeProgress(times(old).position);
        reporter.endFade();
        // Phase 34: only now, after the fade, the old track stops downloading too.
        if (old !== deck()) release(old);
        transitioning = false;
        applyLevels();
      });
    };

    const onTime = (d: Deck) => () => {
      if (d !== deck() && transitioning) reporter.fadeProgress(times(d).position);
      if (d !== deck() || videoOwner) return;
      const el = d.el;
      if (el.currentTime > d.reached) d.reached = el.currentTime;
      const shown = times(d);
      store().setProgress(shown.position, Number.isFinite(shown.duration) ? shown.duration : undefined);
      setMediaPositionState(shown.duration, shown.position, el.playbackRate);
      if (!el.paused && reporting()) reporter.progress(shown.position);
      if (el.paused || transitioning) return;
      if (spanEnded(el.currentTime, d.span)) {
        finishSpan(d);
        return;
      }
      maybePreload();
      const { prefs, sleep } = settings();
      const state = store();
      const current = selectCurrentEntry(state);
      const next = nextEntry(state);
      if (!current || !next || sleep?.kind === "track" || !shouldCrossfade(prefs.crossfade_s, current.track, next.track)) return;
      // Without the graph on iPhone and iPad nothing can fade (the volume is fixed there): play back to back instead.
      if (!graph.attached && webAudioStopsInBackground()) return;
      const startAt = crossfadeStartAt(shown.duration, prefs.crossfade_s);
      if (startAt !== null && shown.position >= startAt && idle().uid === next.uid && idle().el.readyState >= 2) {
        startCrossfade(next, Math.min(prefs.crossfade_s, Math.max(0.5, shown.duration - shown.position)));
      }
    };
    /** Moves on after the current track: switches to a buffered next track (gapless), then tells the store. */
    const advance = (d: Deck) => {
      const { sleep } = settings();
      if (sleep?.kind === "track") {
        settings().setSleep(null);
        store().handleEnded();
        store().pause();
        return;
      }
      const next = nextEntry(store());
      if (next && idle().uid === next.uid) {
        // Gapless: the next track is buffered; start it before the store catches up.
        active = 1 - active;
        currentUid = next.uid;
        setMediaMetadata(next.track);
        deck().fade = 1;
        applyLevels();
        playSafely(deck());
        // Phase 34: the finished deck lets go of its source (a part of a compilation would keep buffering the file).
        release(d);
      }
      store().handleEnded();
      // The same song again without a seek (repeat all with a one-song queue): the sync leaves a deck that has
      // ended alone, so start it over here. play() on an ended element starts from the beginning.
      const after = store();
      if (deck() === d && d.el.ended && after.isPlaying && selectCurrentEntry(after)?.uid === d.uid) playSafely(d);
    };
    /** Puts a deck that isn't playing back at the start of its song (of its span for a part of a compilation). */
    const cueToStart = (d: Deck) => {
      const start = d.span?.start ?? 0;
      try {
        d.el.currentTime = start;
      } catch {
        // not seekable: play() on an ended element starts from the beginning anyway
      }
      d.reached = start;
      store().setProgress(0);
    };
    /** A part of a compilation reached its end: stop before the next song in the file and move on. */
    const finishSpan = (d: Deck) => {
      if (d !== deck() || transitioning) return;
      d.spanStop = true;
      d.el.pause();
      if (reporting()) reporter.progress(times(d).position);
      finishReport();
      advance(d);
    };
    const onEnded = (d: Deck) => () => {
      if (d !== deck() || videoOwner) return;
      if (reporting()) reporter.progress(times(d).position); // the last quarter second or so
      finishReport();
      if (!d.played && !store().isPlaying) {
        // The song reached its end without playing: a position restored at or past its end (another device's saved
        // position, say), and a media element at its end fires "ended" even paused. Nobody pressed play, so don't
        // move on and start the next song by itself (the device playing for the account would stop for it): stay
        // paused, back at the start of the song.
        cueToStart(d);
        return;
      }
      if (endedWithoutPlaying(d.el.duration, d.el.currentTime, d.reached, Boolean(d.span))) {
        // The browser couldn't decode the audio. That's an error, not a finished track, so don't move on (or let
        // autoplay take over) as if it had played.
        store().setPlaying(false);
        store().setStatus("error", "This track could not be played.");
        return;
      }
      advance(d);
    };
    const onMetadata = (d: Deck) => () => {
      if (d === deck() && pendingSeek !== null) {
        try {
          d.el.currentTime = toSourceTime(pendingSeek, d.span);
        } catch {
          // start from the beginning
        }
        pendingSeek = null;
      } else if (d.span && d.el.currentTime < d.span.start - 0.25) {
        // A part of a compilation (playing or buffered next) starts at its span.
        try {
          d.el.currentTime = d.span.start;
        } catch {
          // not seekable yet
        }
      }
      if (d !== deck() || videoOwner) return;
      const shown = times(d);
      if (Number.isFinite(shown.duration)) store().setProgress(shown.position, shown.duration);
    };
    const onDuration = (d: Deck) => () => {
      if (d !== deck() || videoOwner) return;
      const shown = times(d);
      if (Number.isFinite(shown.duration)) store().setProgress(shown.position, shown.duration);
    };
    // "play" and "pause" events arrive after the fact. One that no longer matches the element (it was paused or
    // played again meanwhile) is stale: acting on it would flip the store, which flips the element, which sends
    // another stale event, a play/pause loop every few milliseconds (seen at the end of the queue).
    const onPlay = (d: Deck) => () => {
      if (d !== deck() || d.el.paused || videoOwner) return;
      store().setPlaying(true);
      setMediaPlaybackState("playing");
    };
    const onPlaying = (d: Deck) => () => {
      d.played = true;
      if (d !== deck() || videoOwner) return;
      consecutiveSkips = 0;
      store().setStatus("ready");
      diagnostics.playing();
      const entry = selectCurrentEntry(store());
      if (!entry) return;
      if (reportingUid !== entry.uid) {
        // "playing" comes a moment after the sound began: a song started from its beginning reads a few milliseconds in by
        // then (more on a busy device), and is reported as heard from the start.
        const at = times(d).position;
        reporter.start(entry.track.id, at < FROM_THE_START_S ? 0 : at, store().context, { source: entry.source, speed: d.el.playbackRate });
        reportingUid = entry.uid;
      } else reporter.resync(times(d).position);
    };
    const onSeeked = (d: Deck) => () => {
      if (d === deck()) reporter.resync(times(d).position);
    };
    const onRate = (d: Deck) => () => {
      if (d !== deck()) return;
      if (videoOwner) reporter.rate(songRate());
      else reporter.rate(d.el.playbackRate, d.el.paused ? undefined : times(d).position);
    };
    const onPause = (d: Deck) => () => {
      if (d.spanStop) {
        d.spanStop = false;
        return;
      }
      if (d !== deck() || !d.el.paused || videoOwner) return;
      setMediaPlaybackState("paused");
      if (!d.el.ended && reporting()) {
        reporter.pause(times(d).position);
        diagnostics.stopped();
      }
      if (!d.el.ended && d.el.src && store().isPlaying && d.el.readyState > 0 && !transitioning) store().setPlaying(false);
    };
    const onWaiting = (d: Deck) => () => {
      if (d !== deck() || videoOwner) return;
      store().setStatus("buffering");
      if (d.played && !d.el.seeking && !d.el.paused) diagnostics.waiting();
    };
    const onCanPlay = (d: Deck) => () => {
      if (d === deck() && !videoOwner) store().setStatus("ready");
    };
    const onError = (d: Deck) => () => {
      if (d !== deck()) {
        // A failed preload is retried as a normal load when its turn comes.
        if (d.uid) d.uid = null;
        return;
      }
      // The paused deck behind a video: its stream is loaded again when the song comes back (see playSong).
      if (!d.el.src || !currentUid || d.recovering || videoOwner) return;
      diagnostics.error(mediaErrorCode(d.el.error?.code));
      const entry = selectCurrentEntry(store());
      // Phase 31: on a server with remote storage, ask why first (direct-stream fallback, expired URLs, unreadable
      // tracks). Servers that store everything locally go straight to the error, as before.
      if (entry && entry.uid === d.uid && shouldInvestigate(entry.track, d.el.src)) {
        recover(d, entry);
        return;
      }
      fail(d);
    };
    const fail = (d: Deck) => {
      const entry = selectCurrentEntry(store());
      const code = d.el.error?.code;
      const decodeProblem = code === MediaError.MEDIA_ERR_DECODE || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED;
      const message = !decodeProblem ? LOAD_ERROR : entry?.track.playability && entry.track.playability !== "native" ? TRANSCODE_ERROR : DECODE_ERROR;
      finishReport();
      store().setPlaying(false);
      store().setStatus("error", message);
    };
    /** A track that can't be read now (its location is unavailable, or it's archived): say so and move on. */
    const skip = (entry: QueueEntry, reason: SkipReason) => {
      diagnostics.error("unavailable");
      finishReport();
      consecutiveSkips += 1;
      const moveOn = selectCanNext(store()) && consecutiveSkips < store().queue.length;
      const text = skipToast(entry.track.title, reason, moveOn);
      toast.error(text.message, { description: text.description });
      if (moveOn) {
        store().next();
        return;
      }
      consecutiveSkips = 0;
      store().setPlaying(false);
      store().setStatus("error", `${text.message}.`);
    };
    /** Phase 34: a stream the server refused on purpose: say why, never retry; move on when another track may play. */
    const deny = (entry: QueueEntry, denial: Denial, skippable: boolean) => {
      diagnostics.error("denied");
      finishReport();
      consecutiveSkips += 1;
      const moveOn = skippable && selectCanNext(store()) && consecutiveSkips < store().queue.length;
      const text = denialToast(entry.track.title, denial, moveOn);
      toast.error(text.message, { description: text.description });
      if (moveOn) {
        store().next();
        return;
      }
      consecutiveSkips = 0;
      store().setPlaying(false);
      store().setStatus("error", denial.message);
    };
    /** Asks /stream-info how the failed stream is delivered and whether it can be read, then retries, skips or fails. */
    const recover = (d: Deck, entry: QueueEntry) => {
      const uid = entry.uid;
      const src = d.el.src;
      const started = d.reached > 0;
      const position = times(d).position;
      d.recovering = true;
      store().setStatus("buffering");
      const formats = settings().formats.join(",");
      const deviceId = useConnectStore.getState().deviceId;
      const metered = connectionMetered(currentConnection());
      void tracksApi
        .streamInfo(streamTrackId(src) ?? entry.track.id, { formats: formats || undefined, device_id: deviceId ?? undefined, metered: metered || undefined })
        .then(
          (info) => {
            rememberStreamLimits(info);
            // Phase 36: the preferred file can't be reached and the server now streams another version.
            return { delivery: info.delivery ?? null, availability: info.availability ?? null, denial: null, fallback: info.fallback_reason === "preferred_unreachable" };
          },
          (error: unknown) => {
            const apiError = isApiError(error) ? error : null;
            return { delivery: null, availability: availabilityFromError(apiError), denial: denialFromError(apiError), fallback: false };
          },
        )
        .then(({ delivery, availability, denial, fallback }) => {
          // The listener moved on meanwhile: nothing to do for this deck.
          if (d !== deck() || d.uid !== uid) return;
          d.recovering = false;
          const action = decideRecovery({ proxied: isProxied(src), started, attempts: d.recoveries, delivery, availability: availability ?? entry.track.availability ?? null, denial, fallback });
          if (action.kind === "denied") return deny(entry, action.denial, action.skip);
          if (action.kind === "skip") return skip(entry, action.reason);
          if (action.kind === "fail") return fail(d);
          // Retry the same stream URL (the API signs a fresh storage URL), through Sonara when it's the fallback,
          // and carry on where it was.
          d.recoveries += 1;
          if (started) pendingSeek = position;
          load(d, entry, d.fade, { proxy: action.kind === "proxy" || isProxied(src) });
          if (store().isPlaying) playSafely(d);
          else store().setStatus("ready");
        });
    };

    // ----- Phase 32: handing playback to a music video and back (driven by lib/videos/handoff) -----
    /**
     * Where a video's sound enters the graph: the playing song's deck chain (its default EQ, its own EQ and auto gain),
     * so the video sounds like the song it takes over from. The deck itself is silent while the video owns playback.
     */
    const videoInput = (): AudioNode | null => deck().eqDefault?.input ?? graph.bus ?? graph.master;
    const disconnectVideo = () => {
      stopFade(video);
      video.source?.disconnect();
      video.gain?.disconnect();
      Object.assign(video, { out: null, source: null, gain: null, fade: 0, held: true });
    };
    const connectVideo = (out: VideoOutput) => {
      disconnectVideo();
      video.out = out;
      video.norm = normFor(selectCurrentEntry(store()));
      const ctx = graph.ctx;
      const input = videoInput();
      if (out.element && ctx && graph.attached && input) {
        try {
          const source = ctx.createMediaElementSource(out.element);
          const gain = ctx.createGain();
          gain.gain.value = 0;
          source.connect(gain);
          gain.connect(input);
          Object.assign(video, { source, gain });
          // The gain does the levelling; the video's own volume slider stays an extra control for it.
          out.element.volume = 1;
          if (ctx.state === "suspended") void ctx.resume();
        } catch {
          // Not routable (Web Audio refused the element): it plays with its own volume instead.
        }
      }
      applyOutput();
      applyLevels();
      const mine = out;
      return {
        fade: (level: number, seconds: number, shape?: FadeShape, done?: () => void) => {
          if (video.out !== mine) return;
          if (seconds > 0) return fadeTo(video, level, seconds, done, shape);
          stopFade(video);
          video.fade = level;
          applyLevels();
          done?.();
        },
        hold: (on: boolean) => {
          if (video.out !== mine) return;
          video.held = on;
          applyLevels();
        },
        disconnect: () => {
          if (video.out === mine) disconnectVideo();
        },
      };
    };
    const songRate = () => settings().speedOverride ?? settings().prefs.speed;
    const seekSong = (at: number) => {
      const d = deck();
      if (d.el.readyState > 0) {
        try {
          d.el.currentTime = toSourceTime(at, d.span);
          return;
        } catch {
          // not seekable yet: once the metadata is in
        }
      }
      pendingSeek = at;
    };
    /** The video reached its end: on to the next song, crossfading in over `seconds` when it's buffered. */
    const nextFromVideo = (seconds: number): boolean => {
      const next = nextEntry(store());
      const buffered = Boolean(next && idle().uid === next.uid && idle().el.readyState >= 2);
      if (seconds > 0 && !buffered) return false;
      videoOwner = null;
      const old = deck();
      stopFade(old);
      old.fade = 1;
      const { sleep } = settings();
      if (sleep?.kind === "track") {
        settings().setSleep(null);
        store().handleEnded();
        store().pause();
        return true;
      }
      if (seconds > 0 && next) {
        finishReport();
        active = 1 - active;
        currentUid = next.uid;
        setMediaMetadata(next.track);
        // Phase 34: the song's deck sat paused behind the video; it lets go of its source now.
        release(old);
        deck().fade = 0;
        applyLevels();
        playSafely(deck());
        store().handleEnded();
        fadeTo(deck(), 1, seconds);
        return true;
      }
      applyLevels();
      // The store moves on; the sync switches to the buffered deck (gapless) or loads the next song.
      store().handleEnded();
      return true;
    };
    setVideoEngine({
      song: () => {
        const d = deck();
        return { position: times(d).position, paused: d.el.paused, ready: d.el.readyState >= 3, rate: songRate() };
      },
      fadeSong: (level, seconds, shape, done) => {
        const d = deck();
        if (seconds > 0) return fadeTo(d, level, seconds, done, shape);
        stopFade(d);
        d.fade = level;
        applyLevels();
        done?.();
      },
      playSong: (at) => {
        const d = deck();
        const entry = selectCurrentEntry(store());
        if (!entry || d.uid !== entry.uid) return;
        if (d.el.error) {
          // The stream failed while the video played (an expired link, say): load it again where the song resumes.
          pendingSeek = at ?? times(d).position;
          load(d, entry, d.fade);
        } else if (at !== null) seekSong(at);
        playSafely(d);
      },
      pauseSong: () => deck().el.pause(),
      seekSong,
      nudgeSong: (rate) => {
        deck().el.playbackRate = rate ?? songRate();
      },
      setOwner: (owner) => {
        videoOwner = owner;
      },
      connectVideo,
      preloadNext: () => maybePreload(true),
      nextFromVideo,
      reportProgress: (position) => {
        if (reporting()) reporter.progress(position);
      },
    });

    const listeners: [Deck, string, () => void][] = [];
    for (const d of decks) {
      const add = (event: string, fn: () => void) => {
        d.el.addEventListener(event, fn);
        listeners.push([d, event, fn]);
      };
      add("timeupdate", onTime(d));
      add("durationchange", onDuration(d));
      add("loadedmetadata", onMetadata(d));
      add("play", onPlay(d));
      add("playing", onPlaying(d));
      add("seeked", onSeeked(d));
      add("ratechange", onRate(d));
      add("pause", onPause(d));
      add("waiting", onWaiting(d));
      add("canplay", onCanPlay(d));
      add("ended", onEnded(d));
      add("error", onError(d));
    }
    const onPageHide = () => finishReport({ keepalive: true, cutOff: true });
    window.addEventListener("pagehide", onPageHide);
    // Phones may end a hidden page without another word: say where the play is now.
    const onHidden = () => {
      if (document.visibilityState === "hidden") reporter.flush({ keepalive: true });
    };
    document.addEventListener("visibilitychange", onHidden);

    sync();
    const unsubscribe = usePlayerStore.subscribe((state, previous) => sync(state, previous));
    const unsubscribeSettings = usePlaybackSettings.subscribe((s, prev) => {
      if (s.prefs.eq !== prev.prefs.eq) applyEq();
      if (s.prefs.speed !== prev.prefs.speed || s.speedOverride !== prev.speedOverride) applySpeed(s.prefs);
      if (s.prefs.normalization !== prev.prefs.normalization || s.prefs.preamp_db !== prev.prefs.preamp_db) refreshNorms();
      // Phase 34: buffering ahead turned off: a track already buffering stops.
      if (s.prefs.preload_next !== prev.prefs.preload_next && !mayPreload() && idle().uid && !transitioning) unload(idle());
    });
    applySpeed(settings().prefs);
    applyOutput();
    const unsubscribeTrackEq = useTrackEqStore.subscribe((s, prev) => {
      if (s.byTrack !== prev.byTrack) applyEq();
    });
    const unsubscribeOutput = useOutputDevice.subscribe((s, prev) => {
      if (s.deviceId !== prev.deviceId) applyOutput();
    });
    // A chosen output that was unplugged is used again once it's back.
    navigator.mediaDevices?.addEventListener?.("devicechange", applyOutput);

    // Parts of a compilation end mid-file: check more often than timeupdate so the next song isn't heard.
    const spanTimer = window.setInterval(() => {
      const d = deck();
      if (d.span && !d.el.paused && !transitioning && spanEnded(d.el.currentTime, d.span)) finishSpan(d);
    }, 100);

    // Sleep timer (minutes): fade out, then pause.
    const sleepTimer = window.setInterval(() => {
      const { sleep } = settings();
      if (sleep?.kind !== "minutes" || Date.now() < sleep.endsAt) return;
      settings().setSleep(null);
      if (videoOwner) {
        // A video owns playback: its sound fades out, then the player pauses (which pauses the video).
        if (!videoOwner.playing()) return;
        fadeTo(video, 0, SLEEP_FADE_SECONDS, () => {
          store().pause();
          video.fade = 1;
          applyLevels();
        });
        return;
      }
      const d = deck();
      if (d.el.paused) return;
      fadeTo(d, 0, SLEEP_FADE_SECONDS, () => {
        store().pause();
        d.fade = 1;
        applyLevels();
      });
    }, 1000);

    const unregister = registerMediaSessionHandlers({
      play: () => store().play(),
      pause: () => store().pause(),
      stop: () => store().pause(),
      previoustrack: () => store().previous(),
      nexttrack: () => store().next(),
      seekbackward: (details) => store().seekBy(-(details.seekOffset ?? SEEK_OFFSET_SECONDS)),
      seekforward: (details) => store().seekBy(details.seekOffset ?? SEEK_OFFSET_SECONDS),
      seekto: (details) => {
        if (details.seekTime != null) store().seek(details.seekTime);
      },
    });

    return () => {
      finishReport({ keepalive: true, cutOff: true });
      setActiveReporter(null);
      unsubscribeAccount();
      setVideoEngine(null);
      disconnectVideo();
      unsubscribe();
      unsubscribeSettings();
      unsubscribeTrackEq();
      unsubscribeOutput();
      navigator.mediaDevices?.removeEventListener?.("devicechange", applyOutput);
      setPositionReader(null);
      unregister();
      window.clearInterval(sleepTimer);
      window.clearInterval(spanTimer);
      for (const d of decks) stopFade(d);
      for (const [d, event, fn] of listeners) d.el.removeEventListener(event, fn);
      window.removeEventListener("pagehide", onPageHide);
      document.removeEventListener("visibilitychange", onHidden);
      setSpectrumSource(null);
      setAnalysisSource(null);
      for (const d of decks) {
        d.eqDefault?.dispose();
        d.eqSong?.dispose();
      }
      void graph.ctx?.close();
    };
  }, []);

  return (
    <>
      <PlaybackSettingsSync />
      {/* Phase 31: CORS mode, because the decks feed Web Audio (normalization, the equalizer, visualizers): a direct
          stream from storage without CORS would play silently through it. Streams from this server are same-origin, so
          nothing changes for them; a bucket without CORS fails instead and the player falls back to `proxy=1`. */}
      <audio ref={aRef} preload="metadata" crossOrigin="anonymous" className="hidden" aria-hidden="true" data-testid="audio-deck" />
      <audio ref={bRef} preload="none" crossOrigin="anonymous" className="hidden" aria-hidden="true" data-testid="audio-deck" />
    </>
  );
}
