"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { ListMusic } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { albumsApi, type CatalogFilter } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaybackContext } from "@/lib/player/types";
import { AlbumCard, CARD_GRID, CardGridSkeleton } from "./cards";
import { CollectionActions } from "./collection-actions";
import { PagedTrackList, useTrackPages, type TrackFilter } from "./paged-track-list";

const ALBUM_PAGE = 12;

function AlbumsSection({ filter }: { filter: Omit<CatalogFilter, "uncategorized"> }) {
  const albums = useInfiniteQuery({
    queryKey: queryKeys.albumList(JSON.stringify(filter)),
    queryFn: ({ pageParam }) => albumsApi.list({ ...filter, sort: "title", limit: ALBUM_PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = albums.data?.pages.flatMap((p) => p.items) ?? [];
  if (albums.isPending) return <CardGridSkeleton count={5} />;
  if (albums.isError) return <ErrorState error={albums.error} title="Couldn’t load the albums" onRetry={() => void albums.refetch()} />;
  if (items.length === 0) return null;
  return (
    <section aria-label="Albums" className="grid min-w-0 gap-4">
      <h2 className="text-lg font-semibold tracking-tight">Albums</h2>
      <div className={CARD_GRID} role="list" aria-label="Albums">
        {items.map((album) => (
          <div role="listitem" key={album.id} className="min-w-0">
            <AlbumCard album={album} />
          </div>
        ))}
      </div>
      {albums.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void albums.fetchNextPage()} disabled={albums.isFetchingNextPage}>
          {albums.isFetchingNextPage ? "Loading…" : "Show more albums"}
        </Button>
      )}
    </section>
  );
}

function HeaderActions({ filter, context, label }: { filter: TrackFilter; context: PlaybackContext; label: string }) {
  const pages = useTrackPages(filter);
  const tracks = pages.data?.pages.flatMap((p) => p.items) ?? [];
  return <CollectionActions tracks={tracks} context={context} label={label} addPayload={{ track_ids: tracks.map((t) => t.id) }} disabled={tracks.length === 0} />;
}

/**
 * A browse page for a slice of the library (a genre, an era, uncategorized):
 * header, matching albums, then every matching track.
 */
export function CatalogBrowse({
  eyebrow,
  title,
  description,
  extra,
  trackFilter,
  albumFilter,
  context,
  emptyTitle,
  emptyDescription,
  breadcrumb,
}: {
  eyebrow: string;
  title: string;
  description?: ReactNode;
  extra?: ReactNode;
  trackFilter: TrackFilter;
  /** Omit to hide the albums section (e.g. uncategorized tracks). */
  albumFilter?: Omit<CatalogFilter, "uncategorized">;
  context: PlaybackContext;
  emptyTitle: string;
  emptyDescription?: string;
  breadcrumb?: ReactNode;
}) {
  return (
    <div className="grid min-w-0 gap-8 pt-6">
      <header className="grid min-w-0 gap-4">
        {breadcrumb}
        <div className="grid min-w-0 gap-2">
          <p className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">{eyebrow}</p>
          <h1 className="break-words text-3xl font-semibold tracking-[-0.03em] md:text-5xl" data-testid="browse-title">
            {title}
          </h1>
          {description && <div className="max-w-2xl text-sm text-muted-foreground text-pretty">{description}</div>}
        </div>
        {extra}
        <HeaderActions filter={trackFilter} context={context} label={title} />
      </header>
      {albumFilter && <AlbumsSection filter={albumFilter} />}
      <section aria-label="Tracks" className="grid min-w-0 gap-3">
        <h2 className="text-lg font-semibold tracking-tight">Tracks</h2>
        <PagedTrackList
          filter={trackFilter}
          label="Tracks"
          context={context}
          empty={
            <EmptyState
              icon={ListMusic}
              title={emptyTitle}
              description={emptyDescription}
              action={
                <Button asChild variant="outline">
                  <Link href="/genres">Browse genres</Link>
                </Button>
              }
            />
          }
        />
      </section>
    </div>
  );
}
