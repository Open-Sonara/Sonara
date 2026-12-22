"use client";

/**
 * Sonara Visualizer (Phase 44), U2: a place that can show the gallery's live preview (a card, the preset dialog). The
 * picture itself is `lib/viz-app/center/preview.ts`: one at a time, so starting here stops it elsewhere.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { presetDocument } from "@/lib/viz-app/center/hooks";
import { type PreviewRequest, type PreviewState, previews, setPreviewSong } from "@/lib/viz-app/center/preview";
import { pageHub, playerClock } from "@/lib/viz-app/hub";
import type { PresetRef, VizSafety } from "@/lib/viz-app/types";

let wired = false;

/** Tells the previews about this page's player once: what plays, and the page's one analysis. */
function wire() {
  if (wired) return;
  wired = true;
  previews.useHub(pageHub);
  setPreviewSong(() => {
    const clock = playerClock();
    const track = selectCurrentEntry(usePlayerStore.getState())?.track ?? null;
    const playing = clock.playing() && clock.audible?.() !== false && track !== null;
    return {
      playing,
      track: track ? { id: track.id, title: track.title, artist: track.artists.map((a) => a.name).join(", "), album: track.album?.title ?? null, durationS: track.duration_ms / 1000 } : null,
      artworkUrl: track?.artwork_url ?? null,
    };
  });
}

/** Keeps the previews' stage while a gallery is open; the last one to go disposes it. */
export function useHoldPreviews() {
  useEffect(() => {
    wire();
    return previews.hold();
  }, []);
}

export interface PreviewSource {
  ref: PresetRef | null;
  /** Instead of loading it by `ref` (a template not installed yet). */
  document?: unknown;
  controls?: Readonly<Record<string, unknown>>;
}

export function usePreview(source: PreviewSource, safety: Partial<VizSafety> | null | undefined) {
  const queryClient = useQueryClient();
  const container = useRef<HTMLDivElement>(null);
  const request = useRef<PreviewRequest | null>(null);
  const [state, setState] = useState<PreviewState | null>(null);
  const latest = useRef({ source, safety });
  useEffect(() => {
    latest.current = { source, safety };
  });

  const stop = useCallback(() => {
    if (request.current) previews.stop(request.current);
    request.current = null;
    setState(null);
  }, []);

  const start = useCallback(
    (deliberate: boolean) => {
      const element = container.current;
      if (!element) return;
      wire();
      const { source: what, safety: limits } = latest.current;
      const next: PreviewRequest = {
        container: element,
        ref: what.ref,
        load: () => (what.document !== undefined ? Promise.resolve(what.document) : presetDocument(queryClient, what.ref!)),
        controls: what.controls,
        deliberate,
        safety: limits,
        onState: (s) => {
          if (request.current === next) setState(s);
        },
      };
      request.current = next;
      void previews.play(next);
    },
    [queryClient],
  );

  const setControl = useCallback((id: string, value: unknown) => {
    if (request.current) previews.setControl(request.current, id, value);
  }, []);

  // A card that goes (scrolled away, filtered out) lets go of the picture.
  useEffect(() => stop, [stop]);

  return { container, state, active: state !== null, start, stop, setControl };
}

/** The sentence under a preview: what it reacts to, or why it doesn't move. */
export function previewLabel(state: PreviewState | null): string | null {
  if (!state) return null;
  if (state.phase === "loading") return "Loading the preview…";
  if (state.phase === "failed") return state.reason ?? "The preview couldn’t start.";
  if (state.phase === "still") return "Still picture: reduced motion is on";
  return state.basis === "song" ? "With the song that plays" : "Sample music";
}
