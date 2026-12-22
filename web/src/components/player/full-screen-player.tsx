"use client";

import { ChevronDown, ListMusic, MicVocal } from "lucide-react";
import { useEffect, useState } from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { ExplicitBadge } from "@/components/library/explicit-badge";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { DevicePicker, RemoteBanner } from "@/components/connect/device-picker";
import { VideoToggle } from "@/components/videos/video-toggle";
import { VisualizerToggle } from "@/components/visualizer/player/viz-toggle";
import { VizView } from "@/components/visualizer/player/viz-view";
import { useVizPlayer } from "@/lib/viz-app/player";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { useUiStore } from "@/stores/ui-store";
import { NowPlayingArtwork, VisualizerComponent } from "@/components/modules/component-targets";
import { ModuleSlot } from "@/components/modules/slots";
import { AddCurrentToPlaylist, FavoriteButton, PlayerButton, SeekBar, TransportControls, VolumeControl } from "./player-controls";
import { LyricsPanel } from "./lyrics-panel";
import { nowPlayingArtStyle } from "./now-playing-panel";
import { QueueList } from "./queue-list";
import { SoundMenu, StreamQualityBadge } from "./sound-controls";

/** Expanded player: full screen on phones, a large overlay on desktop. */
export function FullScreenPlayer() {
  const open = useUiStore((s) => s.fullScreenPlayerOpen);
  const setOpen = useUiStore((s) => s.setFullScreenPlayerOpen);
  const { track, remote } = useDisplayedTrack();
  const [side, setSide] = useState<"queue" | "lyrics" | null>(null);
  const showQueue = side !== null;
  // Below 1024px (lg) the queue or the lyrics take the place of the artwork and the controls, and a slim bar keeps the
  // seek bar, previous, play/pause and next at the bottom. Wider, they sit beside the controls.
  const wide = useMediaQuery("(min-width: 64rem)");
  const strip = showQueue && !wide;
  // Phase 44: the Visualizer's view takes the artwork's place; on narrow screens opening it puts the queue or lyrics away.
  const picture = useVizPlayer((s) => s.mode === "view");
  useEffect(
    () =>
      useVizPlayer.subscribe((s, prev) => {
        if (s.mode === "view" && prev.mode !== "view" && !window.matchMedia("(min-width: 64rem)").matches) setSide(null);
      }),
    [],
  );

  return (
    <DialogPrimitive.Root open={open && Boolean(track)} onOpenChange={setOpen}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          className={cn(
            "fixed inset-0 z-50 flex flex-col bg-background pt-safe outline-none",
            "data-open:animate-in data-open:fade-in-0 data-open:slide-in-from-bottom-4 data-closed:animate-out data-closed:fade-out-0 duration-200",
          )}
          aria-describedby={undefined}
          data-viz-host
        >
          <div
            aria-hidden
            className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_top,color-mix(in_oklab,var(--brand)_16%,transparent),transparent_60%)]"
          />
          <header className="relative flex h-14 items-center justify-between px-3 sm:px-6">
            <DialogPrimitive.Close asChild>
              <button
                type="button"
                aria-label="Close full-screen player"
                className="grid size-10 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
              >
                <ChevronDown className="size-5" aria-hidden />
              </button>
            </DialogPrimitive.Close>
            <DialogPrimitive.Title className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground max-[25rem]:sr-only">
              Now playing
            </DialogPrimitive.Title>
            <div className="flex items-center gap-1">
              <VideoToggle className="size-9" />
              <VisualizerToggle size="md" testId="fullscreen-visualizer-toggle" place="view" />
              <DevicePicker size="md" />
              <SoundMenu size="md" />
              <PlayerButton label="Lyrics" pressed={side === "lyrics"} onClick={() => setSide((v) => (v === "lyrics" ? null : "lyrics"))} size="md" testId="fullscreen-lyrics-toggle">
                <MicVocal className="size-4" aria-hidden />
              </PlayerButton>
              <PlayerButton label="Queue" pressed={side === "queue"} onClick={() => setSide((v) => (v === "queue" ? null : "queue"))} size="md">
                <ListMusic className="size-4" aria-hidden />
              </PlayerButton>
            </div>
          </header>

          {track && (
            <div className="relative mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-6 overflow-y-auto px-5 pb-8 sm:px-8 lg:flex-row lg:items-center lg:gap-12" data-np-panel style={nowPlayingArtStyle(track.artwork_url)}>
              {!strip && (
                <div className="flex flex-1 flex-col justify-center gap-6">
                  {picture ? (
                    <VizView className="aspect-square w-full" />
                  ) : (
                    <NowPlayingArtwork track={track} className="mx-auto aspect-square w-full max-w-[min(26rem,70vh)]" rounded="rounded-2xl" sizes="420px" remote={Boolean(remote)} />
                  )}
                  <VisualizerComponent className="mx-auto h-24 max-w-[26rem]" />
                  {/* One column no wider than the screen: a long title truncates instead of widening the controls. */}
                  <div className="mx-auto grid w-full max-w-[26rem] grid-cols-[minmax(0,1fr)] gap-5">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex min-w-0 items-center gap-2">
                          <p className="min-w-0 truncate text-xl font-semibold tracking-tight">{track.title}</p>
                          {track.explicit && <ExplicitBadge />}
                        </div>
                        <p className="truncate text-sm text-muted-foreground">{artistNames(track)}</p>
                      </div>
                      <div className="flex items-center gap-1">
                        <AddCurrentToPlaylist size="md" />
                        <FavoriteButton size="md" />
                      </div>
                    </div>
                    <SeekBar />
                    <div className="flex justify-center">
                      <StreamQualityBadge />
                    </div>
                    <TransportControls />
                    <VolumeControl className="justify-center" sliderClassName="w-40" />
                    <RemoteBanner className="rounded-lg" />
                    <ModuleSlot slot="full_screen.bottom" context={{ track_id: track.id }} />
                  </div>
                </div>
              )}
              {side === "queue" && (
                <div className="min-h-0 flex-1 lg:max-h-[70vh] lg:overflow-y-auto">
                  <QueueList />
                </div>
              )}
              {side === "lyrics" && (
                <div className="scrollbar-thin min-h-0 flex-1 lg:max-h-[70vh] lg:overflow-y-auto">
                  <LyricsPanel large />
                </div>
              )}
            </div>
          )}
          {track && strip && (
            <div className="relative grid gap-1 border-t border-border/60 px-5 pt-2 pb-[max(0.75rem,env(safe-area-inset-bottom))]" data-testid="fullscreen-mini-controls">
              <SeekBar />
              <TransportControls compact />
              <RemoteBanner className="rounded-lg" />
            </div>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
