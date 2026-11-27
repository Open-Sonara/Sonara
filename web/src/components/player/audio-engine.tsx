"use client";

import { useEffect, useRef } from "react";
import {
  registerMediaSessionHandlers,
  setMediaMetadata,
  setMediaPlaybackState,
  setMediaPositionState,
} from "@/lib/player/media-session";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";

const SEEK_OFFSET_SECONDS = 10;

/**
 * Owns the one <audio> element for the whole app. It is mounted by the root
 * providers, so it survives every client-side navigation. State flows
 * store → element through subscriptions; element events flow back into the
 * store.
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

    const playSafely = () => {
      const promise = audio.play();
      if (promise) {
        promise.catch((error: unknown) => {
          if (error instanceof DOMException && error.name === "AbortError") return; // superseded by a new load
          usePlayerStore.getState().setPlaying(false);
          if (error instanceof DOMException && error.name === "NotAllowedError") return; // autoplay blocked
          usePlayerStore.getState().setStatus("error", "This track could not be played.");
        });
      }
    };

    const sync = (state = usePlayerStore.getState(), previous?: ReturnType<typeof usePlayerStore.getState>) => {
      const entry = selectCurrentEntry(state);

      if (!previous || state.volume !== previous.volume || state.muted !== previous.muted) {
        audio.volume = state.volume;
        audio.muted = state.muted;
      }

      if ((entry?.uid ?? null) !== loadedUid.current) {
        loadedUid.current = entry?.uid ?? null;
        setMediaMetadata(entry?.track ?? null);
        if (entry) {
          audio.src = entry.track.stream_url;
          audio.load();
          if (state.isPlaying) playSafely();
        } else {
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
    };
    const onDuration = () => {
      if (Number.isFinite(audio.duration)) store().setProgress(audio.currentTime, audio.duration);
    };
    const onPlay = () => {
      store().setPlaying(true);
      setMediaPlaybackState("playing");
    };
    const onPause = () => {
      setMediaPlaybackState("paused");
      // `ended` handles end-of-track; a load also pauses without user intent.
      if (!audio.ended && audio.src && store().isPlaying && audio.readyState > 0) store().setPlaying(false);
    };
    const onWaiting = () => store().setStatus("buffering");
    const onReady = () => store().setStatus("ready");
    const onEnded = () => store().handleEnded();
    const onError = () => {
      if (!audio.src || !loadedUid.current) return;
      store().setPlaying(false);
      store().setStatus("error", "This track could not be loaded. It may be unavailable or in a format your browser cannot play.");
    };

    audio.addEventListener("timeupdate", onTime);
    audio.addEventListener("durationchange", onDuration);
    audio.addEventListener("loadedmetadata", onDuration);
    audio.addEventListener("play", onPlay);
    audio.addEventListener("pause", onPause);
    audio.addEventListener("waiting", onWaiting);
    audio.addEventListener("canplay", onReady);
    audio.addEventListener("playing", onReady);
    audio.addEventListener("ended", onEnded);
    audio.addEventListener("error", onError);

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
      unsubscribe();
      unregister();
      audio.removeEventListener("timeupdate", onTime);
      audio.removeEventListener("durationchange", onDuration);
      audio.removeEventListener("loadedmetadata", onDuration);
      audio.removeEventListener("play", onPlay);
      audio.removeEventListener("pause", onPause);
      audio.removeEventListener("waiting", onWaiting);
      audio.removeEventListener("canplay", onReady);
      audio.removeEventListener("playing", onReady);
      audio.removeEventListener("ended", onEnded);
      audio.removeEventListener("error", onError);
    };
  }, []);

  return <audio ref={audioRef} preload="metadata" className="hidden" aria-hidden="true" />;
}
