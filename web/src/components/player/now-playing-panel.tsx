"use client";

import { Disc3 } from "lucide-react";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { EmptyState } from "@/components/ui/states";
import { artistNames } from "@/lib/player/types";
import { Artwork } from "./artwork";

/** Large artwork + details for the current track (right panel), or the one another device plays. */
export function NowPlayingPanel() {
  const { track, remote } = useDisplayedTrack();
  if (!track) {
    return (
      <EmptyState
        icon={Disc3}
        title={remote ? `Nothing playing on ${remote.name}` : "Nothing playing"}
        description="When something plays, its artwork and details show here."
      />
    );
  }
  return (
    <div className="grid gap-4">
      <Artwork src={track.artwork_url} size={512} className="aspect-square w-full" rounded="rounded-xl" sizes="320px" />
      <div className="min-w-0">
        <p className="truncate text-lg font-semibold tracking-tight">{track.title}</p>
        <p className="truncate text-sm text-muted-foreground">{artistNames(track)}</p>
        {track.album && <p className="mt-1 truncate text-sm text-muted-foreground">{track.album.title}</p>}
        {remote && <p className="mt-1 truncate text-xs text-brand-text">Playing on {remote.name}</p>}
      </div>
    </div>
  );
}
