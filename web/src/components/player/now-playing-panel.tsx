"use client";

import { useQuery } from "@tanstack/react-query";
import { Disc3 } from "lucide-react";
import Link from "next/link";
import type { CSSProperties } from "react";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { useAppearance } from "@/components/layout/theme-bridge";
import { NowPlayingArtwork, VisualizerComponent } from "@/components/modules/component-targets";
import { ModuleSlot } from "@/components/modules/slots";
import { EmptyState } from "@/components/ui/states";
import { ExplicitBadge } from "@/components/library/explicit-badge";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { artworkUrl, formatLabel } from "@/lib/library/track-mapping";
import { artistNames } from "@/lib/player/types";

/** `--np-art` for the theme's "artwork_blur" Now Playing background (a small thumbnail: it's blurred anyway). */
export function nowPlayingArtStyle(url: string | null | undefined): CSSProperties | undefined {
  const thumb = artworkUrl(url, 256);
  return thumb ? ({ ["--np-art" as string]: `url("${thumb.replace(/["\\\n]/g, "")}")` } as CSSProperties) : undefined;
}

/** Large artwork + details for the current track (right panel), or the one another device plays. */
export function NowPlayingPanel() {
  const { track, remote } = useDisplayedTrack();
  const { components } = useAppearance();
  const showChips = components.now_playing.chips;
  // The full track (format and genres) for the chips under the title.
  const details = useQuery({ queryKey: queryKeys.track(track?.id ?? ""), queryFn: () => tracksApi.get(track!.id), enabled: Boolean(track) && showChips, staleTime: 5 * 60_000 });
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
    <div className="grid gap-4" data-np-panel style={nowPlayingArtStyle(track.artwork_url)}>
      <ModuleSlot slot="now_playing.top" context={{ track_id: track.id }} />
      <NowPlayingArtwork track={track} className="aspect-square w-full" rounded="rounded-xl" sizes="320px" remote={Boolean(remote)} />
      <VisualizerComponent className="h-20" />
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-2">
          <p className="min-w-0 truncate text-lg font-semibold tracking-tight">{track.title}</p>
          {track.explicit && <ExplicitBadge />}
        </div>
        <p className="truncate text-sm text-muted-foreground">{artistNames(track)}</p>
        {track.album && <p className="mt-1 truncate text-sm text-muted-foreground">{track.album.title}</p>}
        {remote && <p className="mt-1 truncate text-xs text-brand-text">Playing on {remote.name}</p>}
      </div>
      {showChips && (format || genres.length > 0) && (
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
      <ModuleSlot slot="now_playing.bottom" context={{ track_id: track.id }} />
    </div>
  );
}
