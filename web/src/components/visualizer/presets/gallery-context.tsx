"use client";

/**
 * Sonara Visualizer (Phase 44), U2: what every card of the gallery needs to know (settings, what the server offers, the
 * sidebar's pins) and the dialogs it opens, given once by the page.
 */
import { useQuery } from "@tanstack/react-query";
import { createContext, useContext, useMemo } from "react";
import { workspaceApi } from "@/lib/api/endpoints";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import type { PresetRef, VizCapabilities, VizSettings } from "@/lib/viz-app/types";

export type DialogPart = "details" | "adjust";

export interface Gallery {
  settings: VizSettings | null;
  capabilities: VizCapabilities | null;
  categoryLabel: (id: string) => string;
  /** Presets pinned to the sidebar, by ref. */
  pinned: ReadonlySet<PresetRef>;
  canStart: boolean;
  open: (preset: GalleryPreset, part?: DialogPart) => void;
  start: (preset: GalleryPreset) => void;
}

const GalleryContext = createContext<Gallery | null>(null);

export const GalleryProvider = GalleryContext.Provider;

export function useGalleryContext(): Gallery {
  const gallery = useContext(GalleryContext);
  if (!gallery) throw new Error("A preset card needs the gallery around it.");
  return gallery;
}

/** The presets in Your Library that are pinned to the sidebar. */
export function usePinnedPresets(): ReadonlySet<PresetRef> {
  const library = useQuery({ queryKey: [...LIBRARY_KEY, "visualizer-pins"], queryFn: () => workspaceApi.library({}), staleTime: 60_000, retry: false });
  return useMemo(() => new Set((library.data?.items ?? []).filter((e) => e.pinned && e.key.startsWith("visualizer:")).map((e) => e.key.slice("visualizer:".length))), [library.data]);
}
