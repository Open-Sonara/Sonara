"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { sendRemoteCommand, useDisplayedTrack, useRemoteDevice, useRemotePosition, useRemoteState } from "@/components/connect/use-remote";
import { useAppearance } from "@/components/layout/theme-bridge";
import { modulesApi, tracksApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { artworkUrl } from "@/lib/library/track-mapping";
import { startAnalysisFeed, type AnalysisFeed } from "@/lib/modules/analysis-feed";
import {
  bridgeMessage,
  BridgeError,
  BRIDGE_PROTOCOL,
  clampHeight,
  ComponentStorage,
  handleRequest,
  RateLimiter,
  responseFor,
  targetRules,
  type BridgeDeps,
  type PlaybackPayload,
} from "@/lib/modules/bridge";
import type { Track } from "@/lib/player/types";
import { readSpectrum } from "@/lib/player/spectrum";
import { coveredPart, overWholeSong, waveformKey, WAVEFORM_STALE_MS } from "@/lib/player/waveform";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import type { ComponentEntry } from "./use-components";

const memoryStore = new Map<string, string>();
/** localStorage, or a memory copy where the browser refuses it (quota errors still reach the component). */
const componentStore = {
  getItem: (key: string) => {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return memoryStore.get(key) ?? null;
    }
  },
  setItem: (key: string, value: string) => {
    try {
      window.localStorage.setItem(key, value);
    } catch (error) {
      if (error instanceof DOMException && error.name === "QuotaExceededError") throw error;
      memoryStore.set(key, value);
    }
  },
  removeItem: (key: string) => {
    try {
      window.localStorage.removeItem(key);
    } catch {
      memoryStore.delete(key);
    }
  },
};

/** Posts to the frame's own window only, with targetOrigin "*" (its origin is opaque). `transfer`: handed over, not copied. */
function postTo(frame: HTMLIFrameElement | null, message: Record<string, unknown>, transfer: Transferable[] = []): void {
  frame?.contentWindow?.postMessage({ sonara: 1, ...message }, "*", transfer);
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
}

async function fetchArtwork(track: Track): Promise<Blob | null> {
  const url = artworkUrl(track.artwork_url, 512);
  if (!url) return null;
  try {
    const response = await fetch(url, { credentials: "same-origin" });
    if (!response.ok) return null;
    const blob = await response.blob();
    return blob.type.startsWith("image/") ? blob : null;
  } catch {
    return null;
  }
}

/** What is playing (here or on the device that holds playback), for `playback` messages. */
function usePlaybackSnapshot() {
  const { track, remote } = useDisplayedTrack();
  const localTime = usePlayerStore((s) => s.currentTime);
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const localDuration = usePlayerStore((s) => s.duration);
  const remoteState = useRemoteState();
  const remotePosition = useRemotePosition();
  const positionMs = Math.round((remote ? remotePosition : localTime) * 1000);
  const playing = Boolean(track) && (remote ? Boolean(remoteState?.playing) : localPlaying);
  const durationMs = track ? (remote ? (remoteState?.duration_ms ?? track.duration_ms) : localDuration > 0 ? Math.round(localDuration * 1000) : track.duration_ms) : 0;
  return { track, positionMs, playing, durationMs };
}

/**
 * A module's custom component in a sandboxed frame (`allow-scripts` only: an opaque origin without network, cookies
 * or Sonara's storage), and its side of the bridge. Messages are accepted only from this frame's own window; what
 * it receives and may ask for follows the capabilities this person's extensions list gave it.
 */
export function ComponentFrame({
  entry,
  context = {},
  className,
  style,
  pointerMs,
  title,
}: {
  entry: ComponentEntry;
  /** A slot's ids (`{ album_id }`…), or nothing. */
  context?: Record<string, string>;
  className?: string;
  style?: CSSProperties;
  /** Seek bars: where the pointer is over the bar (ms), or null when it isn't. */
  pointerMs?: number | null;
  /** The accessible name (defaults to the component's title). */
  title?: string;
}) {
  const { module, component } = entry;
  const frame = useRef<HTMLIFrameElement>(null);
  // The address the frame said `ready` for: a new address (the daily token) reloads it, and it says `ready` again.
  const [readyFor, setReadyFor] = useState<string | null>(null);
  const ready = readyFor === component.url;
  const [height, setHeight] = useState(component.height);
  const [visible, setVisible] = useState(true);
  const router = useRouter();
  const { user } = useAuth();
  const look = useAppearance();
  const remote = useRemoteDevice();
  const caps = component.capabilities;
  const target = component.target;
  const visual = targetRules.visual(target);
  const wantsPlayback = caps.includes("playback.state");
  const wantsWaveform = caps.includes("track.waveform");
  const wantsSpectrum = caps.includes("audio.spectrum");
  const wantsAnalysis = caps.includes("audio.analysis");

  const reducedMotion = prefersReducedMotion() || look.components.effects.motion !== "full";
  const theme = useMemo(
    () => ({ mode: look.mode, tokens: look.tokens, radius: look.radius, font: look.font, components: look.components }),
    [look.mode, look.tokens, look.radius, look.font, look.components],
  );
  const themeSignature = JSON.stringify(theme) + String(reducedMotion);
  const contextSignature = JSON.stringify(context);
  const snapshot = usePlaybackSnapshot();

  // The latest values for the message handler and timers (kept in a ref, written after each render).
  const live = useRef({ theme, reducedMotion, context, snapshot, remote, router, userId: user?.id ?? "anonymous", url: component.url });
  useEffect(() => {
    live.current = { theme, reducedMotion, context, snapshot, remote, router, userId: user?.id ?? "anonymous", url: component.url };
  });

  // --- playback ---------------------------------------------------------------------------------------------
  const artworkFor = useRef<{ id: string; promise: Promise<Blob | null> } | null>(null);
  const artworkSent = useRef<string | null>(null);
  const sending = useRef(false);
  const lastSent = useRef<{ at: number; positionMs: number; playing: boolean } | null>(null);

  const sendPlayback = async () => {
    if (!wantsPlayback) return;
    const s = live.current.snapshot;
    if (!s.track) {
      artworkSent.current = null;
      postTo(frame.current, { type: "playback", track: null, position_ms: 0, playing: false } satisfies Record<string, unknown> & PlaybackPayload);
      lastSent.current = { at: performance.now(), positionMs: 0, playing: false };
      return;
    }
    const track = s.track;
    let artwork: Blob | null | undefined;
    if (artworkSent.current !== track.id) {
      if (sending.current) return; // the message carrying the artwork goes out first
      sending.current = true;
      if (artworkFor.current?.id !== track.id) artworkFor.current = { id: track.id, promise: fetchArtwork(track) };
      artwork = await artworkFor.current.promise;
      sending.current = false;
      if (live.current.snapshot.track?.id !== track.id) return;
      artworkSent.current = track.id;
    }
    const now = live.current.snapshot;
    const payload: PlaybackPayload = {
      track: { id: track.id, title: track.title, artists: track.artists.map((a) => a.name), album: track.album?.title ?? null, duration_ms: now.durationMs, artwork },
      position_ms: now.positionMs,
      playing: now.playing,
    };
    postTo(frame.current, { type: "playback", ...payload });
    lastSent.current = { at: performance.now(), positionMs: now.positionMs, playing: now.playing };
  };
  const sendPlaybackRef = useRef(sendPlayback);
  useEffect(() => {
    sendPlaybackRef.current = sendPlayback;
  });

  // --- waveform (the same fetch and cache as the built-in waveform seek bar) ---------------------------------
  const trackId = snapshot.track?.id ?? null;
  const virtual = Boolean(snapshot.track?.segment);
  const waveform = useQuery({
    queryKey: waveformKey(trackId ?? ""),
    queryFn: ({ signal }) => tracksApi.waveform(trackId!, signal),
    enabled: wantsWaveform && Boolean(trackId) && !virtual,
    staleTime: WAVEFORM_STALE_MS,
    gcTime: WAVEFORM_STALE_MS,
    retry: false,
  });
  const waveformBars = !trackId || virtual ? null : waveform.data?.bars?.length ? waveform.data.bars : waveform.isError || (waveform.data && !waveform.data.bars?.length) ? null : undefined;

  // --- the message handler ----------------------------------------------------------------------------------
  useEffect(() => {
    const limiter = new RateLimiter(30, 1000);
    const deps = (): BridgeDeps => {
      const { remote: holder, router: nav, userId } = live.current;
      return {
        capabilities: component.capabilities,
        playback: holder
          ? {
              play: () => sendRemoteCommand("play"),
              pause: () => sendRemoteCommand("pause"),
              toggle: () => sendRemoteCommand("toggle"),
              next: () => sendRemoteCommand("next"),
              previous: () => sendRemoteCommand("previous"),
              seek: (seconds) => sendRemoteCommand("seek", Math.round(seconds * 1000)),
            }
          : {
              play: () => usePlayerStore.getState().play(),
              pause: () => usePlayerStore.getState().pause(),
              toggle: () => usePlayerStore.getState().togglePlay(),
              next: () => usePlayerStore.getState().next(),
              previous: () => usePlayerStore.getState().previous(),
              seek: (seconds) => usePlayerStore.getState().seek(seconds),
            },
        navigate: (path) => nav.push(path),
        runAction: async (action, value) => {
          try {
            return await modulesApi.action(module.id, action, { value });
          } catch (error) {
            throw new Error(isApiError(error) ? error.message : "The action failed.");
          }
        },
        storage: new ComponentStorage(componentStore, userId, module.id, component.id),
      };
    };
    const onMessage = (event: MessageEvent) => {
      const message = bridgeMessage(event, frame.current?.contentWindow);
      if (!message) return;
      if (message.type === "ready") {
        const { theme: t, reducedMotion: rm, context: ctx, url } = live.current;
        postTo(frame.current, {
          type: "init",
          protocol: BRIDGE_PROTOCOL,
          component: { module: module.id, id: component.id, target: component.target },
          capabilities: component.capabilities,
          context: ctx,
          theme: t,
          reduced_motion: rm,
          locale: typeof navigator !== "undefined" ? navigator.language : "en",
        });
        artworkSent.current = null;
        setReadyFor(url);
        return;
      }
      if (message.type === "resize") {
        if (!targetRules.resize(component.target)) return;
        const h = clampHeight(message.height);
        if (h !== null) setHeight(h);
        return;
      }
      if (message.type === "request") {
        const id = message.id;
        if (!limiter.allow(performance.now())) {
          postTo(frame.current, responseFor(id, { ok: false, error: new BridgeError("rate_limited", "Too many requests; slow down.") }));
          return;
        }
        handleRequest(message.method, message.params, deps()).then(
          (result) => postTo(frame.current, responseFor(id, { ok: true, result })),
          (error: unknown) => postTo(frame.current, responseFor(id, { ok: false, error: error instanceof Error ? error : new BridgeError("failed", "Refused.") })),
        );
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [module.id, component.id, component.target, component.capabilities]);

  // theme and context changes
  const sentTheme = useRef<string | null>(null);
  useEffect(() => {
    if (!ready) {
      sentTheme.current = themeSignature;
      return;
    }
    if (sentTheme.current === themeSignature) return;
    sentTheme.current = themeSignature;
    postTo(frame.current, { type: "theme", theme: live.current.theme, reduced_motion: live.current.reducedMotion });
  }, [ready, themeSignature]);
  const sentContext = useRef<string | null>(null);
  useEffect(() => {
    if (!ready) {
      sentContext.current = contextSignature;
      return;
    }
    if (sentContext.current === contextSignature) return;
    sentContext.current = contextSignature;
    postTo(frame.current, { type: "context", context: live.current.context });
  }, [ready, contextSignature]);

  // playback: on every change (track, playing, a jump in position) and every second while playing
  useEffect(() => {
    if (ready) void sendPlaybackRef.current();
  }, [ready, trackId, snapshot.playing]);
  useEffect(() => {
    if (!ready || !lastSent.current) return;
    const last = lastSent.current;
    const expected = last.positionMs + (last.playing ? performance.now() - last.at : 0);
    if (Math.abs(snapshot.positionMs - expected) > 1500) void sendPlaybackRef.current();
  }, [ready, snapshot.positionMs]);
  useEffect(() => {
    if (!ready || !snapshot.playing) return;
    const timer = window.setInterval(() => void sendPlaybackRef.current(), 1000);
    return () => window.clearInterval(timer);
  }, [ready, snapshot.playing]);

  // waveform: for the whole song, also when only its beginning was analyzed (a module spreads the bars over all of it)
  const covered = coveredPart(waveform.data);
  useEffect(() => {
    if (!ready || !wantsWaveform || waveformBars === undefined) return;
    postTo(frame.current, { type: "waveform", track_id: trackId, bars: waveformBars && overWholeSong(waveformBars, covered) });
  }, [ready, wantsWaveform, trackId, waveformBars, covered]);

  // pointer (seek bars)
  useEffect(() => {
    if (!ready || !targetRules.pointer(component.target) || pointerMs === undefined) return;
    postTo(frame.current, { type: "pointer", position_ms: pointerMs === null ? null : Math.round(pointerMs) });
  }, [ready, pointerMs, component.target]);

  // visibility (spectrum and analysis only while the frame can be seen)
  useEffect(() => {
    const el = frame.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([e]) => setVisible(e.isIntersecting));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // spectrum: 64 bands, at most 30 a second, only while playing and visible; nothing when the engine has no analyser
  useEffect(() => {
    if (!ready || !wantsSpectrum || !snapshot.playing || !visible || remote) return;
    let raf = 0;
    let last = 0;
    const tick = (now: number) => {
      raf = window.requestAnimationFrame(tick);
      if (now - last < 1000 / 30 || document.visibilityState !== "visible") return;
      last = now;
      const bins = readSpectrum();
      if (bins) postTo(frame.current, { type: "spectrum", bins });
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [ready, wantsSpectrum, snapshot.playing, visible, remote]);

  // analysis (Phase 44): from the page's one analysis, up to 60 a second while the frame can be seen and something plays
  const feed = useRef<AnalysisFeed | null>(null);
  useEffect(() => {
    if (!ready || !wantsAnalysis || !visible) return;
    const started = startAnalysisFeed((message, transfer) => postTo(frame.current, message, transfer));
    feed.current = started;
    return () => {
      feed.current = null;
      started.stop();
    };
  }, [ready, wantsAnalysis, visible]);
  useEffect(() => {
    if (snapshot.playing) feed.current?.wake();
  }, [snapshot.playing, trackId]);

  return (
    <iframe
      ref={frame}
      src={component.url}
      sandbox="allow-scripts"
      referrerPolicy="no-referrer"
      allow=""
      title={title ?? component.title}
      aria-hidden={visual || undefined}
      tabIndex={visual ? -1 : undefined}
      className={cn("block w-full border-0 bg-transparent", visual && "pointer-events-none", className)}
      // color-scheme "light", the scheme of a page that declares none: when the frame's scheme and its page's differ, the
      // browser paints the frame opaque (white under a dark theme) instead of letting the component draw over Sonara's
      // colors. "normal" isn't enough: Chrome then resolves the frame's scheme from the dark page around it.
      style={target === "embed" ? { colorScheme: "light", height, ...style } : { colorScheme: "light", ...style }}
      data-testid="component-frame"
      data-component={`${module.id}:${component.id}`}
      data-target={target}
    />
  );
}
