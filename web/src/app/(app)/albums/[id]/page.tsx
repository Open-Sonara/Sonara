"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Disc3, Mic2 } from "lucide-react";
import { CollectionActions } from "@/components/library/collection-actions";
import { QualityBadge, paletteStyle, usePageTint } from "@/components/library/quality-badge";
import { TrackRow } from "@/components/library/track-list";
import { Artwork } from "@/components/player/artwork";
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { albumsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { playTracks } from "@/lib/library/play";
import { formatLongDuration, groupByDisc, totalDurationMs } from "@/lib/library/track-mapping";
import { formatDate } from "@/lib/utils/format";

const TYPE_LABELS: Record<string, string> = { album: "Album", single: "Single", ep: "EP", compilation: "Compilation", live: "Live album" };

function AlbumSkeleton() {
  return (
    <div className="grid gap-8 pt-6" aria-hidden>
      <div className="flex flex-col gap-6 sm:flex-row sm:items-end">
        <Skeleton className="aspect-square w-48 rounded-xl sm:w-56" />
        <div className="grid flex-1 gap-3">
          <Skeleton className="h-4 w-20" />
          <Skeleton className="h-10 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
      </div>
      <div className="grid gap-2">
        {Array.from({ length: 8 }, (_, i) => (
          <Skeleton key={i} className="h-12" />
        ))}
      </div>
    </div>
  );
}

export default function AlbumPage() {
  const { id } = useParams<{ id: string }>();
  const query = useQuery({ queryKey: queryKeys.album(id), queryFn: () => albumsApi.get(id) });
  usePageTint(query.data?.artwork_colors);

  if (query.isPending) return <AlbumSkeleton />;
  if (query.isError) {
    return (
      <div className="pt-8">
        <ErrorState
          error={query.error}
          title={isApiError(query.error) && query.error.status === 404 ? "This album isn’t in your library" : "Couldn’t load this album"}
          onRetry={isApiError(query.error) && query.error.status === 404 ? undefined : () => void query.refetch()}
        />
      </div>
    );
  }

  const album = query.data;
  const discs = groupByDisc(album.tracks);
  const multiDisc = discs.length > 1;
  const duration = totalDurationMs(album.tracks);
  const typeLabel = album.compilation ? "Compilation" : (TYPE_LABELS[album.album_type ?? "album"] ?? "Album");
  const context = { type: "album", id: album.id };

  return (
    <div className="grid min-w-0 gap-6" style={paletteStyle(album.artwork_colors)}>
      <header className="grid gap-6 pb-2 pt-6">
        <div className="flex min-w-0 flex-col gap-6 sm:flex-row sm:items-end">
          <Artwork src={album.artwork_url} size={512} className="aspect-square w-48 shadow-2xl sm:w-56" rounded="rounded-xl" sizes="224px" priority alt={`Cover of ${album.title}`} />
          <div className="grid min-w-0 gap-2">
            <p className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">{typeLabel}</p>
            <h1 className="text-3xl font-semibold tracking-[-0.03em] text-balance break-words md:text-5xl">{album.title}</h1>
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
              {album.artist ? (
                <Link href={`/artists/${album.artist.id}`} className="font-medium text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring rounded-sm outline-none">
                  {album.artist.name}
                </Link>
              ) : (
                <span className="font-medium text-foreground">{album.compilation ? "Various artists" : "Unknown artist"}</span>
              )}
              {album.year && <span>· {album.year}</span>}
              <span>
                · {album.tracks.length} track{album.tracks.length === 1 ? "" : "s"}, {formatLongDuration(duration)}
              </span>
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <QualityBadge formats={album.tracks.map((t) => t.format)} />
              {(album.label || album.release_date) && (
                <span className="text-xs text-muted-foreground">
                  {[album.release_date ? formatDate(album.release_date) : null, album.label].filter(Boolean).join(" · ")}
                </span>
              )}
            </div>
          </div>
        </div>
        <CollectionActions
          tracks={album.tracks}
          context={context}
          label={album.title}
          favorite={{ type: "album", id: album.id }}
          addPayload={{ album_id: album.id }}
          extraMenu={
            album.artist ? (
              <DropdownMenuItem asChild>
                <Link href={`/artists/${album.artist.id}`}>
                  <Mic2 aria-hidden /> Go to artist
                </Link>
              </DropdownMenuItem>
            ) : undefined
          }
        />
      </header>

      <section aria-label="Tracks" className="grid min-w-0 gap-4">
        {discs.map(({ disc, tracks }) => (
          <div key={disc} className="grid min-w-0 gap-1">
            {multiDisc && (
              <h2 className="flex items-center gap-2 px-2 pb-1 text-sm font-semibold text-muted-foreground">
                <Disc3 className="size-4" aria-hidden /> Disc {disc}
              </h2>
            )}
            <div role="list" aria-label={multiDisc ? `Disc ${disc}` : "Tracks"} className="grid min-w-0 gap-0.5">
              {tracks.map((track) => {
                const index = album.tracks.indexOf(track);
                return (
                  <TrackRow
                    key={track.id}
                    track={track}
                    number={track.track_number ?? index + 1}
                    onPlay={() => playTracks(album.tracks, index, { context })}
                  />
                );
              })}
            </div>
          </div>
        ))}
      </section>
    </div>
  );
}
