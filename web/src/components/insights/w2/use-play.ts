"use client";

/**
 * Sonara Insights (Phase 43), W2: playing what a number is made of: tracks by id, or the recordings behind a row ("what you
 * played of Nena"), most played first. Everything played from here says that it came from Insights.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { insightsApi } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import type { ItemsRequest } from "@/lib/insights/types";
import { playTracks } from "@/lib/library/play";

/** The most tracks one request gives by id. */
const MOST = 200;

export interface Players {
  /** Key of what is being fetched, so its button can say so. */
  busy: string | null;
  /** Play these tracks from `start` on. */
  tracks: (ids: readonly string[], start?: string, shuffle?: boolean) => Promise<void>;
  /** Play the recordings behind a row. */
  behind: (key: string, request: ItemsRequest) => Promise<void>;
}

export function usePlayFromHere(): Players {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (key: string, find: () => Promise<string[]>, shuffle = false) => {
    if (busy !== null) return;
    setBusy(key);
    try {
      const ids = (await find()).slice(0, MOST);
      const found = ids.length ? (await tracksApi.byIds(ids)).items : [];
      if (found.length) playTracks(found, 0, { shuffle, source: { kind: "insights" } });
      else toast.info("None of it is in your library.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t start playback."));
    } finally {
      setBusy(null);
    }
  };
  return {
    busy,
    tracks: (ids, start, shuffle) => run(start ?? "all", async () => ids.slice(Math.max(0, start ? ids.indexOf(start) : 0)), shuffle),
    behind: (key, request) =>
      run(key, async () => {
        const question = { ...request, limit: MOST, offset: 0 };
        const found = await queryClient.fetchQuery({ queryKey: insightsKeys.items(question), queryFn: () => insightsApi.items(question), staleTime: 60_000 });
        return found.items.flatMap((i) => i.track_id ?? []);
      }),
  };
}
