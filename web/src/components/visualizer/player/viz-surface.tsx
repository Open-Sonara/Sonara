"use client";

/**
 * Sonara Visualizer (Phase 44): a place for the player's one picture. While it's on the page the picture is drawn in it;
 * when it goes, the picture goes back to the place before (or stops drawing). Loads the session, and with it the engine,
 * when it mounts: mount it only once somebody asked to see the picture. A module's visualizer the person chose shows in
 * the place the picture is drawn in now, over the resting stage.
 */
import { useEffect, useRef, useState } from "react";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { loadVizSession, useVizPlayer, vizSessionLoaded } from "@/lib/viz-app/player";
import { useVizModule, VizModuleFrame } from "./viz-module";

export interface SurfaceInsets {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

const NONE: SurfaceInsets = { top: 0, right: 0, bottom: 0, left: 0 };

/** What a screen reader hears: the preset (or the module's visualizer) and the song it moves to. */
export function useVizLabel(): string {
  const name = useVizPlayer((s) => s.shown?.name ?? null);
  const stage = useVizPlayer((s) => s.stage?.state ?? null);
  const moduleViz = useVizModule();
  const { track } = useDisplayedTrack();
  const picture = moduleViz ? `${moduleViz.title}, a visualizer of ${moduleViz.moduleName}` : stage === "stopped" ? "A lighter picture" : name ? `Visualizer preset ${name}` : "Visualizer";
  return track ? `${picture}, moving to ${track.title} by ${artistNames(track)}` : picture;
}

export function VizSurface({
  place,
  className,
  insets = NONE,
  shift = NONE,
}: {
  place: "view" | "immersive" | "ambient" | "preview" | "test";
  className?: string;
  /** Room that controls over the picture take, in CSS pixels: text and lyrics of presets keep out of it. */
  insets?: SurfaceInsets;
  /** Shares of the picture (0–0.45) added on top: ambient's slow moves. */
  shift?: SurfaceInsets;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const label = useVizLabel();
  const failed = useVizPlayer((s) => s.failed);
  const moduleViz = useVizModule();
  const onTop = useVizPlayer((s) => s.top === place);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const shares = toShares(insets, shift, size);
  const latest = useRef(shares);
  useEffect(() => {
    latest.current = shares;
  });

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    let alive = true;
    let release: (() => void) | null = null;
    useVizPlayer.setState((s) => ({ hosts: s.hosts + 1 }));
    loadVizSession()
      .then(({ vizSession }) => {
        if (alive) release = vizSession().place(element, place, latest.current);
      })
      .catch(() => useVizPlayer.setState({ failed: "The visualizer couldn’t be loaded. The music isn’t affected." }));
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(([entry]) => setSize({ width: entry.contentRect.width, height: entry.contentRect.height }));
    observer?.observe(element);
    return () => {
      alive = false;
      observer?.disconnect();
      try {
        release?.();
      } catch {
        // Letting go never matters to the music.
      }
      useVizPlayer.setState((s) => ({ hosts: Math.max(0, s.hosts - 1) }));
    };
  }, [place]);

  const { top, right, bottom, left } = shares;
  useEffect(() => {
    const element = ref.current;
    if (!element || !vizSessionLoaded()) return;
    void loadVizSession()
      .then(({ vizSession }) => vizSession().setInsets(element, { top, right, bottom, left }))
      .catch(() => undefined);
  }, [top, right, bottom, left]);

  return (
    <div className={cn("relative overflow-hidden bg-black", className)} data-testid={`viz-surface-${place}`}>
      {/* The engine puts its canvas (or the lighter picture's elements) in here; React keeps nothing else in it. */}
      <div ref={ref} role="img" aria-label={label} className="absolute inset-0 [&>*]:absolute [&>*]:inset-0 [&>*]:size-full" />
      {moduleViz && onTop && place !== "test" && <VizModuleFrame module={moduleViz} />}
      {failed && <p className="absolute inset-x-4 bottom-4 rounded-md bg-black/70 px-3 py-2 text-sm text-white">{failed}</p>}
    </div>
  );
}

/** Pixels and shares as the engine takes them: shares of the picture, at most 0.45 from a side. */
export function toShares(px: SurfaceInsets, shift: SurfaceInsets, size: { width: number; height: number } | null): SurfaceInsets {
  const share = (value: number, of: number | undefined, plus: number) => {
    const base = of && of > 0 ? value / of : 0;
    return Math.round(Math.min(0.45, Math.max(0, base + plus)) * 1000) / 1000;
  };
  return {
    top: share(px.top, size?.height, shift.top),
    right: share(px.right, size?.width, shift.right),
    bottom: share(px.bottom, size?.height, shift.bottom),
    left: share(px.left, size?.width, shift.left),
  };
}
