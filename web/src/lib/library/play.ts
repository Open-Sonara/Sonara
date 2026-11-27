"use client";

import { toast } from "sonner";
import type { ApiTrack } from "@/lib/api/types";
import type { PlaybackContext } from "@/lib/player/types";
import { usePlayerStore } from "@/stores/player-store";
import { TRANSCODING_REQUIRED_MESSAGE, isPlayable, preparePlayback, toPlayerTrack } from "./track-mapping";

function skippedNote(skipped: number): string {
  return `${skipped} track${skipped === 1 ? "" : "s"} skipped: transcoding arrives in Phase 8.`;
}

/** Replaces the queue with `tracks` and starts at `startIndex`. */
export function playTracks(
  tracks: ApiTrack[],
  startIndex = 0,
  options: { context?: PlaybackContext | null; shuffle?: boolean } = {},
): boolean {
  const prepared = preparePlayback(tracks, startIndex);
  if (prepared.tracks.length === 0) {
    toast.error(tracks.length === 1 ? TRANSCODING_REQUIRED_MESSAGE : "None of these tracks can be played yet. Transcoding arrives in Phase 8.");
    return false;
  }
  if (prepared.startUnplayable && tracks.length === 1) {
    toast.error(TRANSCODING_REQUIRED_MESSAGE);
    return false;
  }
  const store = usePlayerStore.getState();
  if (options.shuffle !== undefined && options.shuffle !== store.shuffle) store.toggleShuffle();
  const start = options.shuffle ? Math.floor(Math.random() * prepared.tracks.length) : prepared.startIndex;
  store.setQueue(prepared.tracks, start, { autoplay: true, context: options.context ?? null });
  if (prepared.startUnplayable) toast.info("That track needs transcoding (Phase 8), so playback starts with the next one.");
  else if (prepared.skipped > 0) toast.info(skippedNote(prepared.skipped));
  return true;
}

function playableOnly(tracks: ApiTrack[]): ApiTrack[] {
  const playable = tracks.filter(isPlayable);
  const skipped = tracks.length - playable.length;
  if (skipped > 0) toast.info(skippedNote(skipped));
  return playable;
}

export function playNextTracks(tracks: ApiTrack[]): void {
  const playable = playableOnly(tracks);
  if (playable.length === 0) return;
  usePlayerStore.getState().playNext(playable.map(toPlayerTrack));
  toast.success(playable.length === 1 ? `“${playable[0].title}” plays next` : `${playable.length} tracks play next`);
}

export function addTracksToQueue(tracks: ApiTrack[]): void {
  const playable = playableOnly(tracks);
  if (playable.length === 0) return;
  usePlayerStore.getState().addToQueue(playable.map(toPlayerTrack));
  toast.success(playable.length === 1 ? `Added “${playable[0].title}” to the queue` : `Added ${playable.length} tracks to the queue`);
}
