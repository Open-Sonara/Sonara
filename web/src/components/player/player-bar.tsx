"use client";

import { ListMusic, Maximize2, MonitorPlay } from "lucide-react";
import { cn } from "@/lib/utils";
import { selectHasQueue, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { NowPlayingInfo } from "./now-playing-info";
import { AddCurrentToPlaylist, FavoriteButton, PlayerButton, SeekBar, TransportControls, VolumeControl } from "./player-controls";

/** Persistent desktop player (≥ 768px). */
export function PlayerBar({ className }: { className?: string }) {
  const hasQueue = usePlayerStore(selectHasQueue);
  const rightPanelOpen = useUiStore((s) => s.rightPanelOpen);
  const rightPanelTab = useUiStore((s) => s.rightPanelTab);
  const toggleRightPanel = useUiStore((s) => s.toggleRightPanel);
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);

  return (
    <section
      aria-label="Player"
      data-testid="player-bar"
      className={cn(
        "grid h-20 grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1fr)] items-center gap-4 border-t border-sidebar-border bg-sidebar px-4",
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-2">
        <NowPlayingInfo className="min-w-0" />
        <FavoriteButton />
        <AddCurrentToPlaylist />
      </div>

      <div className="flex min-w-0 flex-col items-center gap-1">
        <TransportControls />
        <SeekBar className="max-w-xl" />
      </div>

      <div className="flex min-w-0 items-center justify-end gap-1">
        <PlayerButton
          label="Now playing view"
          pressed={rightPanelOpen && rightPanelTab === "now-playing"}
          onClick={() => toggleRightPanel("now-playing")}
          size="sm"
        >
          <MonitorPlay className="size-4" aria-hidden />
        </PlayerButton>
        <PlayerButton
          label="Queue"
          pressed={rightPanelOpen && rightPanelTab === "queue"}
          onClick={() => toggleRightPanel("queue")}
          size="sm"
          testId="player-queue-toggle"
        >
          <ListMusic className="size-4" aria-hidden />
        </PlayerButton>
        <VolumeControl className="hidden lg:flex" />
        <PlayerButton
          label="Full-screen player"
          onClick={() => setFullScreen(true)}
          disabled={!hasQueue}
          size="sm"
        >
          <Maximize2 className="size-4" aria-hidden />
        </PlayerButton>
      </div>
    </section>
  );
}
