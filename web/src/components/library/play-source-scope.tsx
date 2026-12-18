"use client";

import { createContext, useCallback, useContext, type ReactNode } from "react";
import { sourceHere, sourceOfList } from "@/lib/library/play-source";
import type { PlaybackContext, PlaySource } from "@/lib/player/types";

const Scope = createContext<PlaySource | null>(null);

/**
 * What everything inside is played from (Phase 43), also by its menus and toolbars: `source`, or what the list's `context`
 * says by itself. Where neither says anything the scope around it counts, then the page.
 */
export function PlaySourceScope({ source, context, children }: { source?: PlaySource | null; context?: PlaybackContext | null; children: ReactNode }) {
  const around = useContext(Scope);
  return <Scope.Provider value={source ?? sourceOfList(context) ?? around}>{children}</Scope.Provider>;
}

/** What a play from here is started from; ask when it starts (the page's address counts too). */
export function usePlaySource(): (context?: PlaybackContext | null) => PlaySource | null {
  const around = useContext(Scope);
  return useCallback((context) => sourceOfList(context) ?? around ?? sourceHere(context), [around]);
}
