"use client";

import { toast } from "sonner";
import type { ApiTrack } from "@/lib/api/types";
import type { PlaybackContext, PlaySource } from "@/lib/player/types";
import { playableNow, useOfflineStore } from "@/stores/offline-store";
import { usePlayerStore } from "@/stores/player-store";
import { sourceHere } from "./play-source";
import { TRANSCODING_REQUIRED_MESSAGE, isPlayable, preparePlayback, toPlayerTrack } from "./track-mapping";

function skippedNote(skipped: number): string {
  return `${skipped} track${skipped === 1 ? "" : "s"} skipped.`;
}

/** Replaces the queue with `tracks` and starts at `startIndex`. `source` (Phase 43): what it's played from, where the
 *  context and the page don't say so already. */
export function playTracks(
  tracks: ApiTrack[],
  startIndex = 0,
  options: { context?: PlaybackContext | null; shuffle?: boolean; source?: PlaySource | null } = {},
): boolean {
  const offline = !useOfflineStore.getState().online;
  const available = offline ? tracks.filter((t) => playableNow(t.id)) : tracks;
  if (offline && available.length === 0) {
    toast.error("You’re offline, and none of these tracks are saved on this device.");
    return false;
  }
  const firstIndex = offline ? Math.max(0, available.indexOf(tracks[startIndex])) : startIndex;
  const prepared = preparePlayback(available, firstIndex);
  if (prepared.tracks.length === 0) {
    toast.error(tracks.length === 1 ? TRANSCODING_REQUIRED_MESSAGE : "None of these tracks can be played.");
    return false;
  }
  if (prepared.startUnplayable && tracks.length === 1) {
    toast.error(TRANSCODING_REQUIRED_MESSAGE);
    return false;
  }
  const store = usePlayerStore.getState();
  if (options.shuffle !== undefined && options.shuffle !== store.shuffle) store.toggleShuffle();
  const start = options.shuffle ? Math.floor(Math.random() * prepared.tracks.length) : prepared.startIndex;
  store.setQueue(prepared.tracks, start, { autoplay: true, context: options.context ?? null, source: options.source ?? sourceHere(options.context) });
  if (prepared.startUnplayable) toast.info("That track can’t be played, so playback starts with the next one.");
  else if (prepared.skipped > 0) toast.info(skippedNote(prepared.skipped));
  return true;
}

function playableOnly(tracks: ApiTrack[]): ApiTrack[] {
  const playable = tracks.filter(isPlayable);
  const skipped = tracks.length - playable.length;
  if (skipped > 0) toast.info(skippedNote(skipped));
  return playable;
}

export function playNextTracks(tracks: ApiTrack[], source: PlaySource | null = sourceHere(null)): void {
  const playable = playableOnly(tracks);
  if (playable.length === 0) return;
  usePlayerStore.getState().playNext(playable.map(toPlayerTrack), source);
  toast.success(playable.length === 1 ? `“${playable[0].title}” plays next` : `${playable.length} tracks play next`);
}

export function addTracksToQueue(tracks: ApiTrack[], source: PlaySource | null = sourceHere(null)): void {
  const playable = playableOnly(tracks);
  if (playable.length === 0) return;
  usePlayerStore.getState().addToQueue(playable.map(toPlayerTrack), source);
  toast.success(playable.length === 1 ? `Added “${playable[0].title}” to the queue` : `Added ${playable.length} tracks to the queue`);
}
