"use client";

import { toast } from "sonner";
import type { VideoLink } from "@/lib/api/types";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { audioResume, videoStart } from "./videos";

/** Phase 32: a running handoff between the song and its video (the web app's video stage, lib/videos/handoff). */
export interface VideoHandoffSession {
  /** Back to the song: crossfaded while the video plays, at once otherwise; `failed`: the video broke. */
  close(failed?: boolean): void;
  /** The video reached its end (an embedded player said so). */
  ended(): void;
}

let canHandOff: ((link: VideoLink) => boolean) | null = null;
let session: VideoHandoffSession | null = null;

/** Set by a video stage that can hand over between the song and these videos; null when it goes away. */
export function setVideoHandoff(available: ((link: VideoLink) => boolean) | null): void {
  canHandOff = available;
}

/** The handoff for the open video, set while it runs. */
export function setVideoHandoffSession(next: VideoHandoffSession | null): void {
  session = next;
}

/**
 * Switches to a video. For the track that's playing, it continues at the same moment when the video is the same
 * recording (with the sync offset); otherwise it starts from the beginning and says so. Phase 32: where the stage can
 * hand over, the song keeps playing until the video plays in time and takes over; otherwise the song pauses first.
 */
export function openVideo(trackId: string, link: VideoLink): void {
  const player = usePlayerStore.getState();
  const entry = player.queue[player.index];
  const current = entry?.track.id === trackId;
  const { seconds, seamless } = current ? videoStart(player.currentTime, link) : { seconds: 0, seamless: false };
  const handoff = current && Boolean(canHandOff?.(link));
  if (!handoff) player.pause();
  useVideoStore.getState().open({ trackId, link, startS: seconds, seamless: current && seamless, handoff, uid: current ? entry.uid : undefined });
  if (current && !link.same_recording) toast.info("This video is a different version of the song, so it starts from the beginning.");
}

/** Back to audio: at the matching moment for the same recording, otherwise where the audio was paused. */
export function closeVideo(videoSeconds: number | null, { resume, failed = false }: { resume: boolean; failed?: boolean }): void {
  const active = useVideoStore.getState().active;
  if (active?.handoff && session) {
    // The song is the player: it carries on (or stays paused) from the video's moment.
    session.close(failed);
    return;
  }
  useVideoStore.getState().close();
  if (!active || !resume) return;
  const player = usePlayerStore.getState();
  if (player.queue[player.index]?.track.id !== active.trackId) return;
  const at = active.seamless && videoSeconds !== null ? audioResume(videoSeconds, active.link) : null;
  if (at !== null) player.seek(at);
  player.play();
}

/** The video finished: on to the next track in the queue (Phase 32: crossfaded or gapless, with a handoff). */
export function videoEnded(): void {
  if (useVideoStore.getState().active?.handoff && session) {
    session.ended();
    return;
  }
  useVideoStore.getState().close();
  const player = usePlayerStore.getState();
  player.next();
  player.play();
}
