"use client";

import { useAppearance } from "@/components/layout/theme-bridge";
import { Artwork } from "@/components/player/artwork";
import type { Track } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import { useRemoteState } from "@/components/connect/use-remote";
import { ComponentFrame } from "./component-frame";
import { useComponentRef } from "./use-components";

/**
 * The places custom components can take over (MODULES.md "Targets"), chosen by the theme's components or the
 * person's overrides. A reference to a component that isn't here falls back to the built-in look, silently.
 */

/** `background.component`: behind the page content, receiving no clicks. */
export function BackgroundComponent() {
  const { components } = useAppearance();
  const entry = useComponentRef(components.background.component, "background");
  if (!entry) return null;
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0" data-testid="background-component">
      <ComponentFrame entry={entry} className="size-full" />
    </div>
  );
}

/** `now_playing.visualizer`: in Now Playing and the full-screen player. */
export function VisualizerComponent({ className }: { className?: string }) {
  const { components } = useAppearance();
  const entry = useComponentRef(components.now_playing.visualizer, "visualizer");
  if (!entry) return null;
  return (
    <div aria-hidden className={cn("pointer-events-none w-full", className)} data-testid="visualizer">
      <ComponentFrame entry={entry} className="size-full" />
    </div>
  );
}

/**
 * Now Playing's artwork: the theme's shape (square, rounded, circle, a spinning vinyl while playing), or an
 * `artwork` component in its place. The parent keeps the accessible name either way.
 */
export function NowPlayingArtwork({ track, className, rounded, sizes, remote = false }: { track: Track; className?: string; rounded: string; sizes: string; remote?: boolean }) {
  const { components } = useAppearance();
  const entry = useComponentRef(components.now_playing.artwork_component, "artwork");
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const remotePlaying = Boolean(useRemoteState()?.playing);
  const playing = remote ? remotePlaying : localPlaying;
  const name = track.album ? `Cover of ${track.album.title}` : `Artwork for ${track.title}`;
  if (entry)
    return (
      <div role="img" aria-label={name} className={cn("relative overflow-hidden", rounded, className)} data-testid="artwork-component">
        <ComponentFrame entry={entry} className="absolute inset-0 size-full" />
      </div>
    );
  return <Artwork src={track.artwork_url} size={512} className={className} rounded={rounded} sizes={sizes} alt={name} dataAttrs={{ "data-np-art": "", "data-playing": playing ? "" : undefined }} />;
}
