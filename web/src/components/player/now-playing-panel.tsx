"use client";

import { useQuery } from "@tanstack/react-query";
import { Disc3 } from "lucide-react";
import Link from "next/link";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { EmptyState } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { formatLabel } from "@/lib/library/track-mapping";
import { artistNames } from "@/lib/player/types";
import { Artwork } from "./artwork";

/** Large artwork + details for the current track (right panel), or the one another device plays. */
export function NowPlayingPanel() {
  const { track, remote } = useDisplayedTrack();
  // The full track (format and genres) for the chips under the title.
  const details = useQuery({ queryKey: queryKeys.track(track?.id ?? ""), queryFn: () => tracksApi.get(track!.id), enabled: Boolean(track), staleTime: 5 * 60_000 });
  if (!track) {
    return (
      <EmptyState
        icon={Disc3}
        title={remote ? `Nothing playing on ${remote.name}` : "Nothing playing"}
        description="When something plays, its artwork and details show here."
      />
    );
  }
  const full = details.data?.id === track.id ? details.data : null;
  const format = full?.format ? formatLabel(full.format) : "";
  const genres = (full?.genres ?? []).slice(0, 3);
  return (
    <div className="grid gap-4">
      <Artwork src={track.artwork_url} size={512} className="aspect-square w-full" rounded="rounded-xl" sizes="320px" />
      <div className="min-w-0">
        <p className="truncate text-lg font-semibold tracking-tight">{track.title}</p>
        <p className="truncate text-sm text-muted-foreground">{artistNames(track)}</p>
        {track.album && <p className="mt-1 truncate text-sm text-muted-foreground">{track.album.title}</p>}
        {remote && <p className="mt-1 truncate text-xs text-brand-text">Playing on {remote.name}</p>}
      </div>
      {(format || genres.length > 0) && (
        <ul className="flex flex-wrap gap-1.5" aria-label="About this track" data-testid="now-playing-chips">
          {format && <li className="rounded-full border bg-surface-raised px-2.5 py-0.5 font-mono text-xs">{format}</li>}
          {genres.map((g) => (
            <li key={g.id}>
              <Link href={`/genres/${encodeURIComponent(g.id)}`} className="block rounded-full border bg-surface-raised px-2.5 py-0.5 text-xs outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                {g.name}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
