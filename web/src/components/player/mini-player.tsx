"use client";

import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { NowPlayingInfo } from "./now-playing-info";
import { PlayPauseButton } from "./player-controls";

/** Compact player above the mobile tab bar (< 768px). */
export function MiniPlayer({ className }: { className?: string }) {
  const entry = usePlayerStore(selectCurrentEntry);
  const progress = usePlayerStore((s) => {
    const duration = s.duration > 0 ? s.duration : (selectCurrentEntry(s)?.track.duration_ms ?? 0) / 1000;
    return duration > 0 ? Math.min(1, s.currentTime / duration) : 0;
  });
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);

  return (
    <section
      aria-label="Player"
      data-testid="mini-player"
      className={cn("relative border-t border-sidebar-border bg-surface-raised", className)}
    >
      <div aria-hidden className="absolute inset-x-0 top-0 h-0.5 bg-border">
        <div className="h-full bg-brand transition-[width] duration-200" style={{ width: `${progress * 100}%` }} />
      </div>
      <div className="flex h-14 items-center gap-2 px-3">
        {entry ? (
          <button
            type="button"
            onClick={() => setFullScreen(true)}
            className="min-w-0 flex-1 rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label={`Open full-screen player: ${entry.track.title}`}
          >
            <NowPlayingInfo artworkClassName="size-10" linked={false} />
          </button>
        ) : (
          <NowPlayingInfo className="flex-1" artworkClassName="size-10" />
        )}
        <PlayPauseButton size="md" />
      </div>
    </section>
  );
}
