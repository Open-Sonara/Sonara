"use client";

/**
 * Sonara Blend (Phase 42): what every Blend page needs from the server: the words and limits (`useBlendOptions`) and one
 * Blend (`useBlendQuery`; inside a Blend's pages take `useBlend()` from `components/blend/blend-shell`).
 */
import { useQuery } from "@tanstack/react-query";
import { blendsApi, retryBlends } from "./api";
import { blendKeys } from "./keys";

/** Every choice with its words (`GET /blends/options`). They change only with the server's settings or version. */
export function useBlendOptions() {
  return useQuery({ queryKey: blendKeys.options, queryFn: blendsApi.options, staleTime: 10 * 60_000, retry: retryBlends });
}

export function useBlendQuery(id: string) {
  return useQuery({ queryKey: blendKeys.detail(id), queryFn: () => blendsApi.get(id), retry: retryBlends });
}

/** The words for a code (while the options load, or for a code this server doesn't know: null). */
export function labelOf(list: readonly { id: string; label: string }[] | undefined, id: string | null | undefined): string | null {
  return list?.find((l) => l.id === id)?.label ?? null;
}

/** "3 participants", "1 participant", "3 participants and 2 viewers". */
export function peopleText(blend: { participants: number; viewers: number }): string {
  const count = (n: number, one: string) => `${n.toLocaleString("en-US")} ${n === 1 ? one : `${one}s`}`;
  return blend.viewers > 0 ? `${count(blend.participants, "participant")} and ${count(blend.viewers, "viewer")}` : count(blend.participants, "participant");
}
