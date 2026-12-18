"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { tracksApi, type CatalogFilter } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack, TrackSort } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import type { PlaybackContext } from "@/lib/player/types";
import { PlaySourceScope, usePlaySource } from "./play-source-scope";
import { TrackRow } from "./track-list";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "./track-selection";

const PAGE = 100;
const ROW_HEIGHT = 52;

function scrollParent(): HTMLElement | null {
  return typeof document === "undefined" ? null : document.getElementById("main");
}

export type TrackFilter = CatalogFilter & { sort?: TrackSort; artist_id?: string };

/** Loads `/tracks` pages for a filter (shared with page headers that need the first tracks). */
export function useTrackPages(filter: TrackFilter) {
  return useInfiniteQuery({
    queryKey: queryKeys.trackList(JSON.stringify(filter)),
    queryFn: ({ pageParam }) => tracksApi.list({ ...filter, limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
}

/**
 * A virtualised, endlessly loading track list for a `/tracks` filter, with
 * play from any row and (for metadata editors) checkbox selection.
 */
export function PagedTrackList({
  filter,
  label,
  context,
  empty,
  showAlbum = true,
}: {
  filter: TrackFilter;
  label: string;
  context: PlaybackContext;
  empty: ReactNode;
  showAlbum?: boolean;
}) {
  const pages = useTrackPages(filter);
  const tracks: ApiTrack[] = useMemo(() => pages.data?.pages.flatMap((p) => p.items) ?? [], [pages.data]);
  const order = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useTrackSelection(order);
  const playSource = usePlaySource();
  const canEdit = useCanEditMetadata();
  const listRef = useRef<HTMLDivElement>(null);
  const [scrollMargin, setScrollMargin] = useState(0);
  const count = tracks.length + (pages.hasNextPage ? 1 : 0);
  const hasSelection = selection.ids.length > 0;

  useLayoutEffect(() => {
    const measure = () => {
      const list = listRef.current;
      const main = scrollParent();
      if (!list || !main) return;
      setScrollMargin(list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [pages.isSuccess, hasSelection]);

  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({
    count,
    getScrollElement: scrollParent,
    estimateSize: () => ROW_HEIGHT,
    overscan: 12,
    scrollMargin,
    getItemKey: (index) => tracks[index]?.id ?? `more-${index}`,
  });
  const items = virtualizer.getVirtualItems();
  const lastVisible = items.at(-1)?.index ?? 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = pages;

  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && lastVisible >= tracks.length - 30) void fetchNextPage();
  }, [lastVisible, tracks.length, hasNextPage, isFetchingNextPage, fetchNextPage]);

  if (pages.isPending) return <ListSkeleton rows={6} />;
  if (pages.isError) return <ErrorState error={pages.error} title="Couldn’t load the tracks" onRetry={() => void pages.refetch()} />;
  if (tracks.length === 0) return <>{empty}</>;

  return (
    <PlaySourceScope context={context}>
      <div className="grid min-w-0 gap-2">
        {canEdit && <SelectionToolbar selection={selection} tracks={tracks} total={tracks.length} />}
        <div ref={listRef} role="list" aria-label={label} className="relative min-w-0" style={{ height: virtualizer.getTotalSize() }} data-testid="paged-track-list">
          {items.map((item) => {
            const track = tracks[item.index];
            return (
              <div
                key={item.key}
                data-index={item.index}
                ref={virtualizer.measureElement}
                className="absolute left-0 top-0 w-full"
                style={{ transform: `translateY(${item.start - virtualizer.options.scrollMargin}px)` }}
              >
                {track ? (
                  <TrackRow
                    track={track}
                    number={item.index + 1}
                    onPlay={() => playTracks(tracks, item.index, { context, source: playSource(context) })}
                    showAlbum={showAlbum}
                    showArtwork
                    selected={canEdit && selection.isSelected(track.id)}
                    leading={canEdit ? <SelectCheckbox selection={selection} id={track.id} label={track.title} /> : undefined}
                    rowProps={{ "aria-posinset": item.index + 1 }}
                  />
                ) : (
                  <div className="px-2 py-1.5" aria-hidden>
                    <Skeleton className="h-10" />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </PlaySourceScope>
  );
}
