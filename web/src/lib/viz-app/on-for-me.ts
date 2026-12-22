/**
 * Sonara Visualizer (Phase 44), U5: whether the Visualizer is on for this server and for the signed-in person, as the session
 * already says (`features.visualizer`). It reads what the auth provider fetched and never asks the server itself, so the
 * pages of playlists, Blends, Rewind and Time Machine can offer their visualizer buttons without a request of their own.
 * Not desktop-synced; no `next/*` imports.
 */
import { skipToken, useQuery } from "@tanstack/react-query";
import { queryKeys } from "@/lib/api/query-keys";
import type { MeResponse } from "@/lib/api/types";

export function useVisualizerOnForMe(): boolean {
  return useSessionFacts().visualizer;
}

/** The signed-in person (null: nobody, or not known yet) and whether the Visualizer is on for them, from the session. */
export function useSessionFacts(): { user: MeResponse["user"] | null; visualizer: boolean } {
  const me = useQuery<MeResponse | null>({ queryKey: queryKeys.me, queryFn: skipToken });
  return { user: me.data?.user ?? null, visualizer: me.data?.features?.visualizer === true };
}
