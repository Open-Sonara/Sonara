"use client";

import { Captions, Loader2, Maximize, Minimize2, PictureInPicture2, RectangleHorizontal, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { Video } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { safeStorage } from "@/lib/utils/safe-storage";
import { closeVideo, videoEnded } from "@/lib/videos/switch";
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
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore, type ActiveVideo } from "@/stores/video-store";

const YT_ORIGIN = "https://www.youtube-nocookie.com";
const SPEEDS = ["0.5", "0.75", "1", "1.25", "1.5", "2"];

function fallBack(seconds: number | null, why: string) {
  toast.error(`${why} The audio continues.`);
  closeVideo(seconds, { resume: true });
}

/** YouTube's own player on the privacy-enhanced host; end and errors come back through its postMessage API. */
function YouTubeFrame({ active, onTime }: { active: ActiveVideo; onTime: (t: number) => void }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const last = useRef<number | null>(null);
  const playback = active.link.video.playback;
  const src = playback.type === "youtube" ? youtubeEmbedUrl(playback.embed_url, active.startS, window.location.origin) : null;
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== YT_ORIGIN || event.source !== frame.current?.contentWindow) return;
      let data: { event?: string; info?: unknown } = {};
      try {
        data = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
      } catch {
        return;
      }
      if (data.event === "onStateChange" && data.info === 0) videoEnded();
      else if (data.event === "onError") fallBack(last.current, "YouTube couldn’t play this video.");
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

/** A file from Sonara: checks whether a converted copy is still being made (202) before handing it to <video>. */
function FileVideo({
  active,
  video,
  quality,
  speed,
  captionId,
  onTime,
  videoRef,
}: {
  active: ActiveVideo;
  video: Video;
  quality: string;
  speed: number;
  /** The caption track to show, or null for none. */
  captionId: string | null;
  onTime: (t: number) => void;
  videoRef: React.RefObject<HTMLVideoElement | null>;
}) {
  const playback = video.playback;
  const url = playback.type === "file" ? streamUrlWithQuality(playback.stream_url, quality) : "";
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
    if (videoRef.current) videoRef.current.playbackRate = speed;
  }, [speed, videoRef, ready]);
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
      ref={videoRef}
      src={ready}
      className="size-full bg-black"
      controls
      autoPlay
      playsInline
      onLoadedMetadata={(e) => {
        if (startAt.current > 0) e.currentTarget.currentTime = startAt.current;
        startAt.current = 0;
        e.currentTarget.playbackRate = speed;
      }}
      onTimeUpdate={(e) => onTime(e.currentTarget.currentTime)}
      onEnded={videoEnded}
      onError={() => fallBack(videoRef.current?.currentTime ?? null, "The video couldn’t be played.")}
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

/** The video surface: docked or in theater mode, never playing alongside the audio. */
export function VideoStage() {
  const active = useVideoStore((s) => s.active);
  if (!active) return null;
  return <ActiveVideoStage active={active} />;
}

function ActiveVideoStage({ active }: { active: ActiveVideo }) {
  const theater = useVideoStore((s) => s.theater);
  const setTheater = useVideoStore((s) => s.setTheater);
  const container = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const time = useRef<number | null>(null);
  const [quality, setQuality] = useState("original");
  const [speed, setSpeed] = useState(1);
  const video = active.link.video;
  const { captions, captionId, choose } = useCaptionChoice(video);

  // Audio started again (from the player bar or a key): the video steps aside.
  useEffect(() => {
    return usePlayerStore.subscribe((s, prev) => {
      if (s.isPlaying && !prev.isPlaying) closeVideo(null, { resume: false });
    });
  }, [active]);

  const isFile = video.playback.type === "file";
  const qualities = video.playback.type === "file" ? ["original", ...video.playback.qualities.filter((q) => q !== "original")] : [];
  const pip = isFile && typeof document !== "undefined" && "pictureInPictureEnabled" in document && document.pictureInPictureEnabled;
  const onTime = (t: number) => {
    time.current = t;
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
              {SPEEDS.map((s) => (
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
        {video.playback.type === "youtube" ? (
          <YouTubeFrame key={video.id} active={active} onTime={onTime} />
        ) : video.playback.type === "vimeo" || video.playback.type === "dailymotion" ? (
          <EmbedFrame key={video.id} active={active} onTime={onTime} />
        ) : (
          <FileVideo key={`${video.id}-${quality}`} active={active} video={video} quality={quality} speed={speed} captionId={captionId} onTime={onTime} videoRef={videoRef} />
        )}
      </div>
    </section>
  );
}
