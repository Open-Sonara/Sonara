"use client";

import { useQuery } from "@tanstack/react-query";
import { Clapperboard, Music2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { NOW_PLAYING_KEY } from "@/components/layout/realtime-bridge";
import { cn } from "@/lib/utils";
import { developerApi, videosApi } from "@/lib/api/endpoints";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { closeVideo, openVideo } from "@/lib/videos/switch";
import { playableLink, shouldAutoSwitch } from "@/lib/videos/videos";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { trackVideosKey } from "./track-videos";

/**
 * Audio/Video switch for the playing track, shown only when it has a confirmed video. It follows
 * `music_video.available` from Now Playing when that describes this track, and `prefer_video`.
 */
export function VideoToggle({ className }: { className?: string }) {
  const user = useCurrentUser();
  const canStream = hasPermission(user, "library.stream");
  const trackId = usePlayerStore((s) => s.queue[s.index]?.track.id ?? null);
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const active = useVideoStore((s) => s.active);
  const nowPlaying = useQuery({ queryKey: NOW_PLAYING_KEY, queryFn: developerApi.nowPlaying, enabled: canStream && Boolean(trackId), staleTime: 30_000 });
  const known = nowPlaying.data?.track?.id === trackId ? nowPlaying.data?.music_video.available : undefined;
  const videos = useQuery({ queryKey: [...trackVideosKey(trackId ?? ""), false], queryFn: () => videosApi.forTrack(trackId!), enabled: canStream && Boolean(trackId) && known !== false, staleTime: 60_000 });
  const prefs = useQuery({ queryKey: ["me", "video-preferences"], queryFn: videosApi.preferences, enabled: canStream, staleTime: 5 * 60_000 });
  const link = playableLink(videos.data?.items);
  const autoDone = useRef<string | null>(null);

  // Prefer video: switch on its own once per track, when the track is actually playing.
  useEffect(() => {
    if (!trackId || !link || !isPlaying || autoDone.current === trackId) return;
    if (shouldAutoSwitch(link, prefs.data?.prefer_video ?? false)) {
      autoDone.current = trackId;
      openVideo(trackId, link);
    }
  }, [trackId, link, isPlaying, prefs.data?.prefer_video]);

  if (!trackId || !link) return null;
  const on = active?.trackId === trackId;
  return (
    <button
      type="button"
      onClick={() => (on ? closeVideo(null, { resume: true }) : openVideo(trackId, link))}
      aria-pressed={on}
      aria-label={on ? "Back to audio" : "Watch the music video"}
      title={on ? "Back to audio" : link.same_recording ? "Watch the music video (continues where you are)" : "Watch the music video (a different version, from the start)"}
      className={cn(
        "relative grid size-8 shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
        on && "text-brand-text",
        className,
      )}
      data-testid="video-toggle"
    >
      {on ? <Music2 className="size-4" aria-hidden /> : <Clapperboard className="size-4" aria-hidden />}
      {!on && <span aria-hidden className="absolute top-1 right-1 size-1.5 rounded-full bg-brand" />}
    </button>
  );
}
