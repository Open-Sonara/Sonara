"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";
import { toast } from "sonner";
import { radioApi, recommendationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { HiddenEntityType } from "@/lib/api/types";
import { excludeIds, newRadioTracks, parseRadioContext, radioContext, shouldExtendRadio, type RadioKind } from "@/lib/discovery/discovery";
import { playTracks } from "@/lib/library/play";
import { isPlayable, toPlayerTrack } from "@/lib/library/track-mapping";
import { usePlayerStore } from "@/stores/player-store";

/** Replaces the queue with a radio station seeded from a track or an artist. */
export async function startRadio(kind: RadioKind, id: string, label: string): Promise<void> {
  try {
    const { tracks } = kind === "track" ? await radioApi.track(id) : await radioApi.artist(id);
    if (tracks.length === 0) {
      toast.info("Nothing to play for this station yet.");
      return;
    }
    if (playTracks(tracks, 0, { context: radioContext(kind, id) })) toast.success(`Radio: ${label}`);
  } catch (error) {
    toast.error(errorMessage(error, "Couldn’t start the radio."));
  }
}

/**
 * Keeps a radio station going: when the queue is within a few tracks of the
 * end, fetch more (excluding everything queued) and append. Stops once the
 * server has nothing new for this station.
 */
export function RadioContinuation() {
  const context = usePlayerStore((s) => s.context);
  const index = usePlayerStore((s) => s.index);
  const length = usePlayerStore((s) => s.queue.length);
  const pending = useRef(false);
  const exhausted = useRef<string | null>(null);
  const station = context?.type === "radio" ? context.id : null;

  useEffect(() => {
    if (!station || !shouldExtendRadio({ context, index, length, pending: pending.current, exhausted: exhausted.current === station })) return;
    const parsed = parseRadioContext(context);
    if (!parsed) return;
    pending.current = true;
    const queued = usePlayerStore.getState().queue.map((e) => e.track.id);
    const request = parsed.kind === "track" ? radioApi.track(parsed.seed, excludeIds(queued)) : radioApi.artist(parsed.seed, excludeIds(queued));
    request
      .then(({ tracks }) => {
        const state = usePlayerStore.getState();
        if (state.context?.id !== station) return; // the listener moved on
        const fresh = newRadioTracks(tracks, state.queue.map((e) => e.track.id)).filter(isPlayable);
        if (fresh.length === 0) exhausted.current = station;
        else state.addToQueue(fresh.map(toPlayerTrack));
      })
      .catch(() => {
        // Try again on the next track change rather than looping on errors.
      })
      .finally(() => {
        pending.current = false;
      });
  }, [station, context, index, length]);

  return null;
}

/** "Don't recommend this track/artist". */
export function useHideFromRecommendations() {
  const queryClient = useQueryClient();
  return useCallback(
    async (entityType: HiddenEntityType, entityId: string, label: string) => {
      try {
        await recommendationsApi.hide(entityType, entityId);
        void queryClient.invalidateQueries({ queryKey: ["recommendations"] });
        void queryClient.invalidateQueries({ queryKey: queryKeys.hidden });
        toast.success(`${label} won’t be recommended any more. Undo it in Settings → Recommendations.`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t hide that."));
      }
    },
    [queryClient],
  );
}
