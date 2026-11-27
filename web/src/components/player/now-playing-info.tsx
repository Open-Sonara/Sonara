"use client";

import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { Artwork } from "./artwork";

/** Artwork + title + artists for the current entry, or the empty state. */
export function NowPlayingInfo({ className, artworkClassName }: { className?: string; artworkClassName?: string }) {
  const entry = usePlayerStore(selectCurrentEntry);
  const status = usePlayerStore((s) => s.status);
  const error = usePlayerStore((s) => s.error);

  if (!entry) {
    return (
      <div className={cn("flex min-w-0 items-center gap-3", className)}>
        <Artwork src={null} className={cn("size-12", artworkClassName)} />
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">Nothing playing</p>
          <p className="truncate text-xs text-muted-foreground">Browsing and playing your library arrives in Phase 2.</p>
        </div>
      </div>
    );
  }

  return (
    <div className={cn("flex min-w-0 items-center gap-3", className)}>
      <Artwork src={entry.track.artwork_url} className={cn("size-12", artworkClassName)} />
      <div className="min-w-0">
        <p className="truncate text-sm font-medium" title={entry.track.title}>
          {entry.track.title}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {status === "error" && error ? <span className="text-destructive">{error}</span> : artistNames(entry.track)}
        </p>
      </div>
    </div>
  );
}
