"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { Heart } from "lucide-react";
import Link from "next/link";
import { LoadMore } from "@/components/library/cards";
import { CollectionActions } from "@/components/library/collection-actions";
import { OfflineToggle } from "@/components/offline/offline";
import type { ApiTrack } from "@/lib/api/types";
import { TrackRow } from "@/components/library/track-list";
import { Button } from "@/components/ui/button";
import { ListSkeleton, EmptyState, ErrorState } from "@/components/ui/states";
import { favoritesApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { playTracks } from "@/lib/library/play";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { formatRelativeTime } from "@/lib/utils/format";

async function loadAllLiked(): Promise<ApiTrack[]> {
  const out: ApiTrack[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: { track: ApiTrack }[]; next_cursor: string | null } = await favoritesApi.tracks({ limit: 200, cursor: cursor ?? undefined });
    out.push(...page.items.map((i) => i.track));
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

const PAGE = 100;

export default function LikedSongsPage() {
  const index = usePlaylistsIndex();
  const liked = useInfiniteQuery({
    queryKey: queryKeys.likedTracks,
    queryFn: ({ pageParam }) => favoritesApi.tracks({ limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = liked.data?.pages.flatMap((p) => p.items) ?? [];
  const tracks = items.map((i) => i.track);
  const total = index.data?.liked_count ?? items.length;
  const context = { type: "liked", id: null };

  return (
    <div className="grid min-w-0 gap-6 pt-6">
      <header className="grid gap-6">
        <div className="flex flex-col gap-6 sm:flex-row sm:items-end">
          <div
            className="grid aspect-square w-40 place-items-center rounded-xl bg-[linear-gradient(135deg,color-mix(in_oklab,var(--brand)_70%,black),color-mix(in_oklab,var(--brand)_25%,transparent))] text-brand-foreground shadow-xl sm:w-48"
            aria-hidden
          >
            <Heart className="size-1/3" fill="currentColor" />
          </div>
          <div className="grid gap-2">
            <p className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">Playlist</p>
            <h1 className="text-3xl font-semibold tracking-[-0.03em] md:text-5xl">Liked Songs</h1>
            <p className="text-sm text-muted-foreground">
              {total} track{total === 1 ? "" : "s"}
            </p>
          </div>
        </div>
        <OfflineToggle kind="liked" id={null} name="Liked Songs" artworkUrl={null} loadTracks={loadAllLiked} />
        <CollectionActions tracks={tracks} context={context} label="Liked Songs" addPayload={{ track_ids: tracks.map((t) => t.id) }} disabled={tracks.length === 0} />
      </header>

      {liked.isPending ? (
        <ListSkeleton rows={6} />
      ) : liked.isError ? (
        <ErrorState error={liked.error} title="Couldn’t load your liked songs" onRetry={() => void liked.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Heart}
          title="Songs you like will appear here"
          description="Tap the heart on any track, or in the player, to save it."
          action={
            <Button asChild variant="outline">
              <Link href="/albums">Browse albums</Link>
            </Button>
          }
        />
      ) : (
        <>
          <div role="list" aria-label="Liked songs" className="grid min-w-0 gap-0.5">
            {items.map((item, index) => (
              <TrackRow
                key={item.track.id}
                track={{ ...item.track, liked: true }}
                number={index + 1}
                showAlbum
                showArtwork
                onPlay={() => playTracks(tracks, index, { context })}
                trailingMeta={
                  <span className="hidden w-24 text-right text-xs text-muted-foreground xl:inline" title={item.liked_at}>
                    {formatRelativeTime(item.liked_at)}
                  </span>
                }
              />
            ))}
          </div>
          <LoadMore hasMore={Boolean(liked.hasNextPage)} loading={liked.isFetchingNextPage} onLoad={() => void liked.fetchNextPage()} />
        </>
      )}
    </div>
  );
}
