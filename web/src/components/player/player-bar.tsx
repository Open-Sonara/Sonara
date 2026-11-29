"use client";

import { ListMusic, Maximize2, MicVocal, MonitorPlay } from "lucide-react";
import { cn } from "@/lib/utils";
import { selectHasQueue, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { DevicePicker, RemoteBanner } from "@/components/connect/device-picker";
import { VideoToggle } from "@/components/videos/video-toggle";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { ThemeAreaBackground } from "@/components/layout/theme-bridge";
import { ModuleSlot } from "@/components/modules/slots";
import { NowPlayingInfo } from "./now-playing-info";
import { SoundMenu, StreamQualityBadge } from "./sound-controls";
import { AddCurrentToPlaylist, FavoriteButton, PlayerButton, SeekBar, TransportControls, VolumeControl } from "./player-controls";

/** Persistent desktop player (≥ 768px). */
export function PlayerBar({ className }: { className?: string }) {
  const localHasQueue = usePlayerStore(selectHasQueue);
  const { track: shownTrack } = useDisplayedTrack();
  const hasQueue = localHasQueue || Boolean(shownTrack);
  const rightPanelOpen = useUiStore((s) => s.rightPanelOpen);
  const rightPanelTab = useUiStore((s) => s.rightPanelTab);
  const toggleRightPanel = useUiStore((s) => s.toggleRightPanel);
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);
  const lyricsState = shownTrack?.lyrics;
  const hasLyrics = lyricsState === "synced" || lyricsState === "available";
  const lyricsLabel = lyricsState === "synced" ? "Lyrics (synced)" : "Lyrics";

  return (
    <section aria-label="Player" data-testid="player-bar" className={cn("relative isolate border-t border-sidebar-border", className)}>
    <ThemeAreaBackground area="player" />
    <div className="grid h-20 grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1fr)] items-center gap-4 px-4" data-pb-grid>
      <div className="flex min-w-0 items-center gap-2" data-pb-info>
        <div className="grid min-w-0 gap-0.5">
          <NowPlayingInfo className="min-w-0" />
        </div>
        <FavoriteButton />
        <AddCurrentToPlaylist />
      </div>

      <div className="flex min-w-0 flex-col items-center gap-1" data-pb-center>
        <div data-pb-transport>
          <TransportControls />
        </div>
        <div className="flex w-full justify-center" data-pb-seek>
          <SeekBar className="max-w-xl" />
        </div>
      </div>

      <div className="flex min-w-0 items-center justify-end gap-1" data-pb-extras>
        {shownTrack && <ModuleSlot slot="player.extra" context={{ track_id: shownTrack.id }} className="mr-1" />}
        <StreamQualityBadge className="mr-1 hidden xl:inline-flex" />
        <VideoToggle />
        <DevicePicker />
        <PlayerButton
          label={lyricsLabel}
          pressed={rightPanelOpen && rightPanelTab === "lyrics"}
          onClick={() => toggleRightPanel("lyrics")}
          disabled={!hasQueue}
          size="sm"
          testId="player-lyrics-toggle"
        >
          <MicVocal className="size-4" aria-hidden />
          {hasLyrics && <span aria-hidden className="absolute right-1 top-1 size-1.5 rounded-full bg-brand" />}
        </PlayerButton>
        <SoundMenu />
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
    </div>
    <RemoteBanner />
    </section>
  );
}
