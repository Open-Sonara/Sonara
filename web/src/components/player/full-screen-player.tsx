"use client";

import { ChevronDown, ListMusic } from "lucide-react";
import { useState } from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { Artwork } from "./artwork";
import { AddCurrentToPlaylist, FavoriteButton, PlayerButton, SeekBar, TransportControls, VolumeControl } from "./player-controls";
import { QueueList } from "./queue-list";

/** Expanded player: full screen on phones, a large overlay on desktop. */
export function FullScreenPlayer() {
  const open = useUiStore((s) => s.fullScreenPlayerOpen);
  const setOpen = useUiStore((s) => s.setFullScreenPlayerOpen);
  const entry = usePlayerStore(selectCurrentEntry);
  const [showQueue, setShowQueue] = useState(false);

  return (
    <DialogPrimitive.Root open={open && Boolean(entry)} onOpenChange={setOpen}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          className={cn(
            "fixed inset-0 z-50 flex flex-col bg-background outline-none",
            "data-open:animate-in data-open:fade-in-0 data-open:slide-in-from-bottom-4 data-closed:animate-out data-closed:fade-out-0 duration-200",
          )}
          aria-describedby={undefined}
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
            <DialogPrimitive.Title className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              Now playing
            </DialogPrimitive.Title>
            <PlayerButton label="Queue" pressed={showQueue} onClick={() => setShowQueue((v) => !v)} size="md">
              <ListMusic className="size-4" aria-hidden />
            </PlayerButton>
          </header>

          {entry && (
            <div className="relative mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-6 overflow-y-auto px-5 pb-8 sm:px-8 lg:flex-row lg:items-center lg:gap-12">
              <div className={cn("flex flex-1 flex-col justify-center gap-6", showQueue && "max-lg:hidden")}>
                <Artwork
                  src={entry.track.artwork_url}
                  size={512}
                  className="mx-auto aspect-square w-full max-w-[min(26rem,70vh)]"
                  rounded="rounded-2xl"
                  sizes="420px"
                />
                <div className="mx-auto grid w-full max-w-[26rem] gap-5">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="truncate text-xl font-semibold tracking-tight">{entry.track.title}</p>
                      <p className="truncate text-sm text-muted-foreground">{artistNames(entry.track)}</p>
                    </div>
                    <div className="flex items-center gap-1">
                      <AddCurrentToPlaylist size="md" />
                      <FavoriteButton size="md" />
                    </div>
                  </div>
                  <SeekBar />
                  <TransportControls />
                  <VolumeControl className="justify-center" />
                </div>
              </div>
              {showQueue && (
                <div className="min-h-0 flex-1 lg:max-h-[70vh] lg:overflow-y-auto">
                  <QueueList />
                </div>
              )}
            </div>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
