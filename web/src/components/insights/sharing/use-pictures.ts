"use client";

/** Sonara Insights (Phase 43), W5: pictures the server draws, for a card somebody is working on and for a link that isn't made yet. */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { cardsApi, linksApi } from "@/lib/insights/w5/api";
import { busyDelay, retryBusy } from "@/lib/insights/w5/busy";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { CardAsk, DesignChoice, LinkAsk } from "@/lib/insights/w5/types";

const KEPT = { staleTime: 60_000, gcTime: 60_000, retry: retryBusy, retryDelay: busyDelay, placeholderData: keepPreviousData } as const;

export function useCardPicture(asked: { card: CardAsk; design: DesignChoice } | null, enabled = true) {
  return useQuery({
    queryKey: sharingKeys.cardPicture(asked?.card ?? null, asked?.design ?? null),
    queryFn: ({ signal }) => cardsApi.picture(asked!.card, asked!.design, "png", signal),
    enabled: enabled && asked !== null,
    ...KEPT,
  });
}

export function useLinkPicture(ask: LinkAsk, enabled = true) {
  return useQuery({
    queryKey: [...sharingKeys.linkPreview(ask), "picture"],
    queryFn: ({ signal }) => linksApi.picture(ask, "png", signal),
    enabled: enabled && ask.kind === "card",
    ...KEPT,
  });
}
