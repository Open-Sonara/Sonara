"use client";

import { toast } from "sonner";
import type { VideoLink } from "@/lib/api/types";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { audioResume, videoStart } from "./videos";

/**
 * Switches to a video. For the track that's playing, it continues at the same moment when the video is the same
 * recording (with the sync offset); otherwise it starts from the beginning and says so. Audio is paused first.
 */
export function openVideo(trackId: string, link: VideoLink): void {
  const player = usePlayerStore.getState();
  const current = player.queue[player.index]?.track.id === trackId;
  const { seconds, seamless } = current ? videoStart(player.currentTime, link) : { seconds: 0, seamless: false };
  player.pause();
  useVideoStore.getState().open({ trackId, link, startS: seconds, seamless: current && seamless });
  if (current && !link.same_recording) toast.info("This video is a different version of the song, so it starts from the beginning.");
}

/** Back to audio: at the matching moment for the same recording, otherwise where the audio was paused. */
export function closeVideo(videoSeconds: number | null, { resume }: { resume: boolean }): void {
  const active = useVideoStore.getState().active;
  useVideoStore.getState().close();
  if (!active || !resume) return;
  const player = usePlayerStore.getState();
  if (player.queue[player.index]?.track.id !== active.trackId) return;
  const at = active.seamless && videoSeconds !== null ? audioResume(videoSeconds, active.link) : null;
  if (at !== null) player.seek(at);
  player.play();
}

/** The video finished: on to the next track in the queue. */
export function videoEnded(): void {
  useVideoStore.getState().close();
  const player = usePlayerStore.getState();
  player.next();
  player.play();
}
