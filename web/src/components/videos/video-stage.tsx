"use client";

import { Captions, Loader2, Maximize, Minimize2, PictureInPicture2, RectangleHorizontal, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { videosApi } from "@/lib/api/endpoints";
import type { Video, VideoLink } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { withProxy } from "@/lib/player/stream-recovery";
import { videoEngine } from "@/lib/player/video-bridge";
import { safeStorage } from "@/lib/utils/safe-storage";
import { VideoHandoff } from "@/lib/videos/handoff";
import { watchCounter } from "@/lib/videos/plays";
import { fileSurface, youtubeSurface } from "@/lib/videos/surfaces";
import { releaseVideoPicture, setVideoPicture, type VideoService } from "@/lib/videos/video-picture";
import { closeVideo, setVideoHandoff, setVideoHandoffSession, videoEnded } from "@/lib/videos/switch";
import {
  captionPreferenceKey,
  captionTitle,
  embedStartUrl,
  parseCaptionPreference,
  pickCaption,
  serializeCaptionPreference,
  streamUrlWithQuality,
  youtubeEmbedUrl,
} from "@/lib/videos/videos";
import { cn } from "@/lib/utils";
import { useConnectStore } from "@/stores/connect-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore, type ActiveVideo, type HandoffPhase } from "@/stores/video-store";

const YT_ORIGIN = "https://www.youtube-nocookie.com";
const SPEEDS = ["0.5", "0.75", "1", "1.25", "1.5", "2"];

function fallBack(seconds: number | null, why: string) {
  toast.error(`${why} The audio continues.`);
  closeVideo(seconds, { resume: true, failed: true });
}

/**
 * Phase 32: the videos the stage hands over to and from without pausing the song: files in a <video> (precisely) and
 * YouTube's player (best effort). Vimeo and Dailymotion keep pausing the song: their players aren't driven here.
 */
export function canHandOff(link: VideoLink): boolean {
  const type = link.video.playback.type;
  return (type === "file" || type === "youtube") && videoEngine() !== null;
}

/** YouTube's own player on the privacy-enhanced host; end and errors come back through its postMessage API. */
/** Phase 44: an embedded player is on the page; the visualizer keeps beside it, never over it. */
function useEmbedPicture(frame: React.RefObject<HTMLIFrameElement | null>, service: VideoService, shown: boolean) {
  useEffect(() => {
    const el = frame.current;
    if (!el || !shown) return;
    setVideoPicture({ kind: "embed", service, element: el });
    return () => releaseVideoPicture(el);
  }, [frame, service, shown]);
}

function YouTubeFrame({ active, onTime, session }: { active: ActiveVideo; onTime: (t: number) => void; session: VideoHandoff | null }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const last = useRef<number | null>(null);
  const surface = useRef<ReturnType<typeof youtubeSurface> | null>(null);
  const playback = active.link.video.playback;
  // With a handoff it starts muted while the song plays on (the address doesn't change once the session is there).
  const src = playback.type === "youtube" ? youtubeEmbedUrl(playback.embed_url, active.startS, window.location.origin, { muted: Boolean(active.handoff) }) : null;
  useEmbedPicture(frame, "YouTube", Boolean(src));
  useEffect(() => {
    if (!session) return;
    const yt = youtubeSurface((message) => frame.current?.contentWindow?.postMessage(message, YT_ORIGIN), (event) => session.event(event));
    surface.current = yt;
    session.attach(yt);
    return () => {
      session.detach(yt);
      surface.current = null;
    };
  }, [session]);
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== YT_ORIGIN || event.source !== frame.current?.contentWindow) return;
      let data: { event?: string; info?: unknown } = {};
      try {
        data = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
      } catch {
        return;
      }
      if (!data || typeof data !== "object") return;
      surface.current?.receive(data);
      if (data.event === "onError") fallBack(last.current, "YouTube couldn’t play this video.");
      else if (data.event === "onStateChange" && data.info === 0 && !surface.current) videoEnded();
      else if (data.event === "infoDelivery" && data.info && typeof data.info === "object" && "currentTime" in data.info) {
        const t = Number((data.info as { currentTime: unknown }).currentTime);
        if (Number.isFinite(t)) {
          last.current = t;
          onTime(t);
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [onTime]);
  if (!src) return <p className="p-6 text-sm text-white">This YouTube link can’t be embedded.</p>;
  return (
    <iframe
      ref={frame}
      src={src}
      title={`Video: ${active.link.video.title}`}
      className="size-full border-0"
      allow="autoplay; encrypted-media; picture-in-picture; fullscreen"
      allowFullScreen
      referrerPolicy="strict-origin-when-cross-origin"
      onLoad={() => frame.current?.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), YT_ORIGIN)}
      data-testid="video-youtube"
    />
  );
}

const VIMEO_ORIGIN = "https://player.vimeo.com";

/**
 * Vimeo (`player.vimeo.com`, no tracking) or Dailymotion in their own players, starting at the right moment
 * (`#t=<s>s` or `start=<s>`) with autoplay. Vimeo reports its end, errors and position through its postMessage API;
 * Dailymotion has no such API here, so "Back to audio" stays the way out if it can't play.
 */
function EmbedFrame({ active, onTime }: { active: ActiveVideo; onTime: (t: number) => void }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const last = useRef<number | null>(null);
  const playback = active.link.video.playback;
  const vimeo = playback.type === "vimeo";
  const src = playback.type === "file" ? null : embedStartUrl(playback, active.startS);
  useEffect(() => {
    if (!vimeo) return;
    const listen = () => {
      for (const value of ["ended", "error", "timeupdate"]) frame.current?.contentWindow?.postMessage({ method: "addEventListener", value }, VIMEO_ORIGIN);
    };
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== VIMEO_ORIGIN || event.source !== frame.current?.contentWindow) return;
      let data: { event?: string; data?: unknown } = {};
      try {
        data = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
      } catch {
        return;
      }
      if (!data || typeof data !== "object") return;
      if (data.event === "ready") listen();
      else if (data.event === "ended") videoEnded();
      else if (data.event === "error") fallBack(last.current, "Vimeo couldn’t play this video.");
      else if (data.event === "timeupdate" && data.data && typeof data.data === "object" && "seconds" in data.data) {
        const t = Number((data.data as { seconds: unknown }).seconds);
        if (Number.isFinite(t)) {
          last.current = t;
          onTime(t);
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [vimeo, onTime]);
  const service = vimeo ? "Vimeo" : "Dailymotion";
  useEmbedPicture(frame, service, Boolean(src));
  if (!src) return <p className="p-6 text-sm text-white">This {service} link can’t be embedded.</p>;
  return (
    <iframe
      ref={frame}
      src={src}
      title={`Video: ${active.link.video.title}`}
      className="size-full border-0"
      allow="autoplay; fullscreen; picture-in-picture; encrypted-media"
      allowFullScreen
      referrerPolicy="strict-origin-when-cross-origin"
      data-testid="video-embed"
      data-source={playback.type}
    />
  );
}

/**
 * A file from Sonara: checks whether a converted copy is still being made (202) before handing it to <video>. With a
 * handoff (Phase 32) it starts muted and the session starts, lines up and levels it; its sound then goes through the
 * player's Web Audio graph, which needs CORS for a direct stream from storage (it falls back to `proxy=1`).
 */
function FileVideo({
  active,
  video,
  quality,
  speed,
  captionId,
  onTime,
  videoRef,
  session,
}: {
  active: ActiveVideo;
  video: Video;
  quality: string;
  speed: number;
  /** The caption track to show, or null for none. */
  captionId: string | null;
  onTime: (t: number) => void;
  videoRef: React.RefObject<HTMLVideoElement | null>;
  session: VideoHandoff | null;
}) {
  const playback = video.playback;
  const handoff = Boolean(active.handoff);
  const [proxied, setProxied] = useState(false);
  const [deviceId] = useState(() => useConnectStore.getState().deviceId); // kept: another address would start over
  const direct = playback.type === "file" ? streamUrlWithQuality(playback.stream_url, quality, deviceId) : "";
  const url = proxied ? withProxy(direct) : direct;
  const captions = video.captions ?? [];
  const [ready, setReady] = useState<string | null>(null);
  const [preparing, setPreparing] = useState(false);
  const startAt = useRef(active.startS);
  // Show only the chosen caption track (the others stay disabled, so they aren't even loaded).
  useEffect(() => {
    const el = videoRef.current;
    if (!el) return;
    el.querySelectorAll("track").forEach((t) => {
      t.track.mode = t.dataset.captionId === captionId ? "showing" : "disabled";
    });
  }, [captionId, ready, videoRef]);
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const probe = async () => {
      try {
        const response = await fetch(url, { headers: { Range: "bytes=0-0" }, credentials: "same-origin" });
        if (cancelled) return;
        if (response.status === 202) {
          const body = (await response.json().catch(() => ({}))) as { retry_after_s?: number };
          setPreparing(true);
          timer = setTimeout(probe, Math.max(2, body.retry_after_s ?? 5) * 1000);
          return;
        }
        if (response.status === 409) return fallBack(null, "This video needs converting, but that isn’t possible on this server.");
        if (!response.ok && response.status !== 206) return fallBack(null, "The video couldn’t be loaded.");
        setPreparing(false);
        setReady(url);
      } catch {
        if (!cancelled) fallBack(null, "The video couldn’t be loaded.");
      }
    };
    void probe();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [url]);
  useEffect(() => {
    if (session) session.setSpeed(speed);
    else if (videoRef.current) videoRef.current.playbackRate = speed;
  }, [speed, videoRef, ready, session]);
  // Phase 44: the visualizer may show this video in its picture (it only reads it).
  useEffect(() => {
    const el = videoRef.current;
    if (!el || !ready) return;
    setVideoPicture({ kind: "file", element: el });
    return () => releaseVideoPicture(el);
  }, [ready, videoRef]);
  // Phase 32: the handoff drives this element (a new one for each address, so its sound can be routed afresh).
  useEffect(() => {
    const el = videoRef.current;
    if (!session || !el || !ready) return;
    const surface = fileSurface(el, (event) => session.event(event));
    session.attach(surface);
    return () => {
      session.detach(surface);
      surface.dispose();
    };
  }, [session, ready, videoRef]);
  if (!ready) {
    return (
      <div className="grid size-full place-items-center p-6 text-center text-sm text-white" role="status">
        <span className="flex items-center gap-2">
          <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
          {preparing ? "Preparing this video: it’s converted once so your browser can play it." : "Loading the video…"}
        </span>
      </div>
    );
  }
  return (
    <video
      key={ready}
      ref={videoRef}
      src={ready}
      className="size-full bg-black"
      controls
      autoPlay
      playsInline
      muted={handoff}
      crossOrigin={handoff ? "anonymous" : undefined}
      onLoadedMetadata={(e) => {
        if (handoff) return; // the session starts it at the song's moment
        if (startAt.current > 0) e.currentTarget.currentTime = startAt.current;
        startAt.current = 0;
        e.currentTarget.playbackRate = speed;
      }}
      onTimeUpdate={(e) => onTime(e.currentTarget.currentTime)}
      onEnded={handoff ? undefined : videoEnded}
      onError={() => {
        // A direct stream from storage without CORS can't feed Web Audio: once more, through Sonara.
        if (handoff && !proxied) return setProxied(true);
        fallBack(videoRef.current?.currentTime ?? null, "The video couldn’t be played.");
      }}
      data-testid="video-file"
    >
      {captions.map((c) => (
        <track key={c.id} kind="subtitles" src={c.url} srcLang={c.language ?? undefined} label={c.label} default={c.id === captionId} data-caption-id={c.id} />
      ))}
    </video>
  );
}

/** Off, or one of the video's caption tracks; the choice is remembered per user on this device. */
function useCaptionChoice(video: Video) {
  const { user } = useAuth();
  const key = user ? captionPreferenceKey(user.id) : null;
  const captions = useMemo(() => video.captions ?? [], [video.captions]);
  const [chosen, setChosen] = useState<{ videoId: string; captionId: string | null } | null>(null);
  const remembered = useMemo(() => pickCaption(captions, parseCaptionPreference(key ? safeStorage.getItem(key) : null))?.id ?? null, [captions, key]);
  const captionId = chosen?.videoId === video.id ? chosen.captionId : remembered;
  const choose = (id: string | null) => {
    setChosen({ videoId: video.id, captionId: id });
    if (key) safeStorage.setItem(key, serializeCaptionPreference(captions.find((c) => c.id === id) ?? null));
  };
  return { captions, captionId, choose };
}

/** What the stage says while the song and the video hand over (while loading, the players show their own progress). */
export function handoffStatus(phase: HandoffPhase | null, sameRecording: boolean): string | null {
  if (phase === "syncing") return sameRecording ? "Syncing with the song…" : "Switching to the video…";
  if (phase === "returning") return "Back to the song…";
  return null;
}

/** The video surface: docked or in theater mode. The song hands over to it and back (Phase 32). */
export function VideoStage() {
  const active = useVideoStore((s) => s.active);
  // Tells openVideo that this stage can keep the song playing until the video takes over.
  useEffect(() => {
    setVideoHandoff(canHandOff);
    return () => setVideoHandoff(null);
  }, []);
  if (!active) return null;
  return <ActiveVideoStage key={active.openId} active={active} />;
}

/** The handoff for this opening of the video, once the stage is up (null without one). */
function useHandoff(active: ActiveVideo): VideoHandoff | null {
  const [session, setSession] = useState<VideoHandoff | null>(null);
  useEffect(() => {
    const engine = videoEngine();
    if (!active.handoff || !active.uid || !engine) return;
    const handoff = new VideoHandoff(
      {
        engine,
        player: usePlayerStore,
        crossfadeSeconds: () => usePlaybackSettings.getState().prefs.crossfade_s,
        sleepAfterTrack: () => usePlaybackSettings.getState().sleep?.kind === "track",
        setPhase: (phase) => useVideoStore.getState().setPhase(phase),
        close: () => useVideoStore.getState().close(),
      },
      { link: active.link, uid: active.uid },
    );
    setVideoHandoffSession(handoff);
    queueMicrotask(() => setSession(handoff));
    return () => {
      setVideoHandoffSession(null);
      handoff.dispose();
    };
  }, [active]);
  return session;
}

function ActiveVideoStage({ active }: { active: ActiveVideo }) {
  const theater = useVideoStore((s) => s.theater);
  const setTheater = useVideoStore((s) => s.setTheater);
  const phase = useVideoStore((s) => s.phase);
  const container = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const time = useRef<number | null>(null);
  const [quality, setQuality] = useState("original");
  // With a handoff the video runs at the song's speed, so the two line up.
  const [speed, setSpeed] = useState(() => (active.handoff ? (videoEngine()?.song().rate ?? 1) : 1));
  const video = active.link.video;
  const { captions, captionId, choose } = useCaptionChoice(video);
  const session = useHandoff(active);
  const status = active.handoff ? handoffStatus(phase, active.link.same_recording) : null;
  const speeds = SPEEDS.includes(String(speed)) ? SPEEDS : [...SPEEDS, String(speed)].sort((a, b) => Number(a) - Number(b));

  // Without a handoff, audio started again (from the player bar or a key) means the video steps aside. With one, the
  // player bar controls the video.
  useEffect(() => {
    if (active.handoff) return;
    return usePlayerStore.subscribe((s, prev) => {
      if (s.isPlaying && !prev.isPlaying) closeVideo(null, { resume: false });
    });
  }, [active]);

  const isFile = video.playback.type === "file";
  const qualities = video.playback.type === "file" ? ["original", ...video.playback.qualities.filter((q) => q !== "original")] : [];
  const pip = isFile && typeof document !== "undefined" && "pictureInPictureEnabled" in document && document.pictureInPictureEnabled;
  // Phase 43: one play per opening, once the video itself was watched long enough (with a handoff: not while it lines
  // up, muted, behind the song).
  const [plays] = useState(() => watchCounter(video.counts_after_ms, () => void videosApi.played(video.id).catch(() => undefined)));
  const onTime = (t: number) => {
    time.current = t;
    plays.onTime(t, !active.handoff || useVideoStore.getState().phase === "video");
  };
  const fullscreen = () => {
    const el = container.current;
    if (!el) return;
    if (document.fullscreenElement) void document.exitFullscreen();
    else void el.requestFullscreen?.();
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input, select, [role=combobox]")) return;
    const v = videoRef.current;
    if (e.key === "f") fullscreen();
    else if (e.key === "t") setTheater(!theater);
    else if (e.key === "Escape" && !document.fullscreenElement) closeVideo(time.current, { resume: true });
    else if (v && e.key === "ArrowRight") v.currentTime += 5;
    else if (v && e.key === "ArrowLeft") v.currentTime = Math.max(0, v.currentTime - 5);
    else if (v && e.key === " " && e.target === container.current) {
      if (v.paused) void v.play();
      else v.pause();
    }
    else return;
    e.preventDefault();
  };
  return (
    <section
      ref={container}
      aria-label={`Video: ${video.title}`}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      className={cn(
        "fixed z-40 flex flex-col overflow-hidden bg-black shadow-2xl outline-none",
        theater ? "inset-x-0 top-0 bottom-36 md:bottom-24" : "right-3 bottom-40 w-[min(28rem,calc(100vw-1.5rem))] rounded-2xl md:bottom-28",
      )}
      data-testid="video-stage"
      data-handoff={active.handoff ? (phase ?? "loading") : "off"}
    >
      <div className="flex min-w-0 items-center gap-1 bg-black/80 px-2 py-1.5 text-white">
        <p className="min-w-0 flex-1 truncate px-1 text-sm font-medium">{video.title}</p>
        {isFile && qualities.length > 1 && (
          <Select value={quality} onValueChange={setQuality}>
            <SelectTrigger size="sm" className="h-7 w-24 border-white/20 bg-transparent text-xs text-white" aria-label="Quality">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {qualities.map((q) => (
                <SelectItem key={q} value={q}>
                  {q === "original" ? "Original" : q}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {isFile && (
          <Select value={String(speed)} onValueChange={(v) => setSpeed(Number(v))}>
            <SelectTrigger size="sm" className="h-7 w-20 border-white/20 bg-transparent text-xs text-white" aria-label="Speed">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {speeds.map((s) => (
                <SelectItem key={s} value={s}>
                  {s}×
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {isFile && captions.length > 0 && (
          <Select value={captionId ?? "off"} onValueChange={(v) => choose(v === "off" ? null : v)}>
            <SelectTrigger size="sm" className="h-7 w-auto max-w-32 gap-1 border-white/20 bg-transparent text-xs text-white" aria-label="Captions" data-testid="video-captions">
              <Captions className="size-3.5" aria-hidden />
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="off">Off</SelectItem>
              {captions.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {captionTitle(c)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {pip && (
          <Button size="icon-sm" variant="ghost" className="text-white hover:bg-white/10" aria-label="Picture in picture" onClick={() => void videoRef.current?.requestPictureInPicture?.()}>
            <PictureInPicture2 aria-hidden />
          </Button>
        )}
        <Button size="icon-sm" variant="ghost" className="text-white hover:bg-white/10" aria-label={theater ? "Leave theater mode (T)" : "Theater mode (T)"} aria-pressed={theater} onClick={() => setTheater(!theater)}>
          {theater ? <Minimize2 aria-hidden /> : <RectangleHorizontal aria-hidden />}
        </Button>
        <Button size="icon-sm" variant="ghost" className="text-white hover:bg-white/10" aria-label="Full screen (F)" onClick={fullscreen}>
          <Maximize aria-hidden />
        </Button>
        <Button size="icon-sm" variant="ghost" className="text-white hover:bg-white/10" aria-label="Back to audio (Esc)" onClick={() => closeVideo(time.current, { resume: true })} data-testid="video-close">
          <X aria-hidden />
        </Button>
      </div>
      <div className={cn("relative min-h-0 flex-1", !theater && "aspect-video")}>
        {/* Over the picture (the native controls are at the bottom), so the stage doesn't change size. */}
        <p
          role="status"
          className={status ? "pointer-events-none absolute top-2 left-2 z-10 max-w-[calc(100%-1rem)] truncate rounded-md bg-black/75 px-2 py-0.5 text-xs text-white" : "sr-only"}
          data-testid="video-handoff-status"
        >
          {status}
        </p>
        {video.playback.type === "youtube" ? (
          <YouTubeFrame key={video.id} active={active} onTime={onTime} session={session} />
        ) : video.playback.type === "vimeo" || video.playback.type === "dailymotion" ? (
          <EmbedFrame key={video.id} active={active} onTime={onTime} />
        ) : (
          <FileVideo key={`${video.id}-${quality}`} active={active} video={video} quality={quality} speed={speed} captionId={captionId} onTime={onTime} videoRef={videoRef} session={session} />
        )}
      </div>
    </section>
  );
}
