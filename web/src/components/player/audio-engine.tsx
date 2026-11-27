"use client";

import { useEffect, useRef } from "react";
import { playbackApi } from "@/lib/api/endpoints";
import { ListeningReporter } from "@/lib/player/listening-reporter";
import {
  registerMediaSessionHandlers,
  setMediaMetadata,
  setMediaPlaybackState,
  setMediaPositionState,
} from "@/lib/player/media-session";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";

const SEEK_OFFSET_SECONDS = 10;

const LOAD_ERROR = "This track couldn’t be loaded. The file may be missing or unreadable.";
const DECODE_ERROR_SOME_BROWSERS =
  "Your browser can’t decode this file (ALAC, for example, plays only in Safari). Server-side transcoding arrives in Phase 8.";
const DECODE_ERROR = "Your browser can’t decode this file’s format.";

/**
 * Owns the one <audio> element for the whole app. It is mounted by the root
 * providers, so it survives every client-side navigation. State flows
 * store → element through subscriptions; element events flow back into the
 * store and into listening reports.
 */
export function AudioEngine() {
  const audioRef = useRef<HTMLAudioElement>(null);
  const loadedUid = useRef<string | null>(null);

  // Persisted queue/volume and UI preferences are restored on the client only.
  useEffect(() => {
    void usePlayerStore.persist.rehydrate();
    void useUiStore.persist.rehydrate();
  }, []);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;

    const reporter = new ListeningReporter({
      send: (body, { keepalive }) => playbackApi.event(body, { keepalive }),
    });
    /** Queue entry the reporter's current play belongs to. */
    let reportingUid: string | null = null;
    /** Seek to apply once a newly loaded source has metadata (restored queues). */
    let pendingSeek: number | null = null;

    const playSafely = () => {
      const promise = audio.play();
      if (promise) {
        promise.catch((error: unknown) => {
          if (error instanceof DOMException && error.name === "AbortError") return; // superseded by a new load
          usePlayerStore.getState().setPlaying(false);
          if (error instanceof DOMException && error.name === "NotAllowedError") return; // autoplay blocked
          if (error instanceof DOMException && error.name === "NotSupportedError") return; // reported by onError
          usePlayerStore.getState().setStatus("error", "This track could not be played.");
        });
      }
    };

    const finishReport = (keepalive = false) => {
      reporter.finish({ keepalive });
      reportingUid = null;
    };

    const sync = (state = usePlayerStore.getState(), previous?: ReturnType<typeof usePlayerStore.getState>) => {
      const entry = selectCurrentEntry(state);

      if (!previous || state.volume !== previous.volume || state.muted !== previous.muted) {
        audio.volume = state.volume;
        audio.muted = state.muted;
      }

      if ((entry?.uid ?? null) !== loadedUid.current) {
        finishReport();
        loadedUid.current = entry?.uid ?? null;
        setMediaMetadata(entry?.track ?? null);
        if (entry) {
          pendingSeek = state.seekRequest && state.seekRequest.time > 0 ? state.seekRequest.time : null;
          audio.src = entry.track.stream_url;
          audio.load();
          if (state.isPlaying) playSafely();
        } else {
          pendingSeek = null;
          audio.pause();
          audio.removeAttribute("src");
          audio.load();
          setMediaPlaybackState("none");
        }
        return;
      }

      if (state.seekRequest && state.seekRequest !== previous?.seekRequest) {
        try {
          audio.currentTime = state.seekRequest.time;
        } catch {
          // Not seekable yet; the store already reflects the requested time.
        }
      }

      if (entry) {
        if (state.isPlaying && audio.paused) playSafely();
        else if (!state.isPlaying && !audio.paused) audio.pause();
      }
    };

    sync();
    const unsubscribe = usePlayerStore.subscribe((state, previous) => sync(state, previous));

    const store = () => usePlayerStore.getState();
    const onTime = () => {
      store().setProgress(audio.currentTime, Number.isFinite(audio.duration) ? audio.duration : undefined);
      setMediaPositionState(audio.duration, audio.currentTime, audio.playbackRate);
      if (!audio.paused && reportingUid === loadedUid.current) reporter.progress(audio.currentTime);
    };
    const onMetadata = () => {
      if (pendingSeek !== null) {
        try {
          audio.currentTime = pendingSeek;
        } catch {
          // ignore: start from the beginning
        }
        pendingSeek = null;
      }
      if (Number.isFinite(audio.duration)) store().setProgress(audio.currentTime, audio.duration);
    };
    const onDuration = () => {
      if (Number.isFinite(audio.duration)) store().setProgress(audio.currentTime, audio.duration);
    };
    const onPlay = () => {
      store().setPlaying(true);
      setMediaPlaybackState("playing");
    };
    const onPlaying = () => {
      store().setStatus("ready");
      const entry = selectCurrentEntry(store());
      if (!entry) return;
      if (reportingUid !== entry.uid) {
        reporter.start(entry.track.id, audio.currentTime, store().context);
        reportingUid = entry.uid;
      } else {
        reporter.resync(audio.currentTime);
      }
    };
    const onSeeked = () => reporter.resync(audio.currentTime);
    const onPause = () => {
      setMediaPlaybackState("paused");
      // `ended` handles end-of-track; a load also pauses without user intent.
      if (!audio.ended && audio.src && store().isPlaying && audio.readyState > 0) store().setPlaying(false);
    };
    const onWaiting = () => store().setStatus("buffering");
    const onCanPlay = () => store().setStatus("ready");
    const onEnded = () => {
      finishReport();
      store().handleEnded();
    };
    const onError = () => {
      if (!audio.src || !loadedUid.current) return;
      const entry = selectCurrentEntry(store());
      const code = audio.error?.code;
      const decodeProblem = code === MediaError.MEDIA_ERR_DECODE || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED;
      const message = !decodeProblem
        ? LOAD_ERROR
        : entry?.track.playability === "some_browsers"
          ? DECODE_ERROR_SOME_BROWSERS
          : code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED
            ? `${LOAD_ERROR} ${DECODE_ERROR}`
            : DECODE_ERROR;
      finishReport();
      store().setPlaying(false);
      store().setStatus("error", message);
    };
    const onPageHide = () => finishReport(true);

    audio.addEventListener("timeupdate", onTime);
    audio.addEventListener("durationchange", onDuration);
    audio.addEventListener("loadedmetadata", onMetadata);
    audio.addEventListener("play", onPlay);
    audio.addEventListener("playing", onPlaying);
    audio.addEventListener("seeked", onSeeked);
    audio.addEventListener("pause", onPause);
    audio.addEventListener("waiting", onWaiting);
    audio.addEventListener("canplay", onCanPlay);
    audio.addEventListener("ended", onEnded);
    audio.addEventListener("error", onError);
    window.addEventListener("pagehide", onPageHide);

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
      finishReport(true);
      unsubscribe();
      unregister();
      audio.removeEventListener("timeupdate", onTime);
      audio.removeEventListener("durationchange", onDuration);
      audio.removeEventListener("loadedmetadata", onMetadata);
      audio.removeEventListener("play", onPlay);
      audio.removeEventListener("playing", onPlaying);
      audio.removeEventListener("seeked", onSeeked);
      audio.removeEventListener("pause", onPause);
      audio.removeEventListener("waiting", onWaiting);
      audio.removeEventListener("canplay", onCanPlay);
      audio.removeEventListener("ended", onEnded);
      audio.removeEventListener("error", onError);
      window.removeEventListener("pagehide", onPageHide);
    };
  }, []);

  return <audio ref={audioRef} preload="metadata" className="hidden" aria-hidden="true" />;
}
