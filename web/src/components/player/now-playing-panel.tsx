"use client";

import { Disc3 } from "lucide-react";
import { EmptyState } from "@/components/ui/states";
import { artistNames } from "@/lib/player/types";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { Artwork } from "./artwork";

/** Large artwork + details for the current track (right panel). */
export function NowPlayingPanel() {
  const entry = usePlayerStore(selectCurrentEntry);
  if (!entry) {
    return (
      <EmptyState
        icon={Disc3}
        title="Nothing playing"
        description="When something plays, its artwork and details show here."
      />
    );
  }
  return (
    <div className="grid gap-4">
      <Artwork src={entry.track.artwork_url} size={512} className="aspect-square w-full" rounded="rounded-xl" sizes="320px" />
      <div className="min-w-0">
        <p className="truncate text-lg font-semibold tracking-tight">{entry.track.title}</p>
        <p className="truncate text-sm text-muted-foreground">{artistNames(entry.track)}</p>
        {entry.track.album && <p className="mt-1 truncate text-sm text-muted-foreground">{entry.track.album.title}</p>}
      </div>
    </div>
  );
}
