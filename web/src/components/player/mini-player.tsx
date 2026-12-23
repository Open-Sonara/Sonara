"use client";

import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { DevicePicker, RemoteBanner } from "@/components/connect/device-picker";
import { useDisplayedTrack, useRemotePosition, useRemoteState } from "@/components/connect/use-remote";
import { VisualizerToggle } from "@/components/visualizer/player/viz-toggle";
import { NowPlayingInfo } from "./now-playing-info";
import { NextButton, PlayPauseButton, PreviousButton } from "./player-controls";

/**
 * Compact player above the mobile tab bar (< 768px): the track (a tap opens the full-screen player, with the seek bar,
 * shuffle, repeat, the queue, lyrics and the sound settings), the Visualizer (from 400 px, so the title keeps its room;
 * narrower, it's in the full-screen player), the device menu, and previous, play/pause and next.
 */
export function MiniPlayer({ className }: { className?: string }) {
  const { track, remote } = useDisplayedTrack();
  const localProgress = usePlayerStore((s) => {
    const duration = s.duration > 0 ? s.duration : (selectCurrentEntry(s)?.track.duration_ms ?? 0) / 1000;
    return duration > 0 ? Math.min(1, s.currentTime / duration) : 0;
  });
  const remoteState = useRemoteState();
  const remotePosition = useRemotePosition();
  const progress = remote ? (remoteState?.duration_ms ? Math.min(1, (remotePosition * 1000) / remoteState.duration_ms) : 0) : localProgress;
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);

  return (
    <section
      aria-label="Player"
      data-testid="mini-player"
      className={cn("relative border-t border-sidebar-border bg-surface-raised", className)}
    >
      {/* The seek line's colors: the text color on a muted track. */}
      <div aria-hidden className="absolute inset-x-0 top-0 h-0.5 bg-[var(--seek-rest)]">
        <div className="h-full bg-[var(--seek-played)] transition-[width] duration-200" style={{ width: `${progress * 100}%` }} />
      </div>
      <div className="flex h-14 items-center gap-2 px-3">
        {track ? (
          <button
            type="button"
            onClick={() => setFullScreen(true)}
            className="min-w-0 flex-1 rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
            data-testid="mini-player-open"
          >
            <span className="sr-only">Open full-screen player: </span>
            <NowPlayingInfo artworkClassName="size-10" linked={false} />
          </button>
        ) : (
          <NowPlayingInfo className="flex-1" artworkClassName="size-10" />
        )}
        <VisualizerToggle size="md" className="hidden min-[400px]:grid" testId="mini-visualizer-toggle" />
        <DevicePicker size="md" />
        <div className="flex shrink-0 items-center" role="group" aria-label="Playback">
          <PreviousButton />
          <PlayPauseButton size="md" />
          <NextButton />
        </div>
      </div>
      <RemoteBanner />
    </section>
  );
}
