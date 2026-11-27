"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { Disc3, Mic2 } from "lucide-react";
import Link from "next/link";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Button } from "@/components/ui/button";
import { albumsApi, artistsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { AlbumSort } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { safeStorage } from "@/lib/utils/safe-storage";
import { useState } from "react";
import { AlbumCard, ArtistCard, CARD_GRID, CardGridSkeleton, LoadMore } from "./cards";

const PAGE = 48;

const SORTS: { value: AlbumSort; label: string }[] = [
  { value: "title", label: "Title" },
  { value: "added", label: "Recently added" },
  { value: "year", label: "Release year" },
  { value: "artist", label: "Artist" },
];

function EmptyLibrary({ what }: { what: string }) {
  const { user } = useAuth();
  return (
    <EmptyState
      icon={Disc3}
      title={`No ${what} yet`}
      description="Sonara lists music once a library folder has been scanned."
      action={
        hasPermission(user, "library.manage") ? (
          <Button asChild variant="outline">
            <Link href="/settings/library">Manage library folders</Link>
          </Button>
        ) : undefined
      }
    />
  );
}

export function AlbumsBrowser({ storageKey = "sonara.albums.sort" }: { storageKey?: string }) {
  const [sort, setSortState] = useState<AlbumSort>(() => {
    const saved = safeStorage.getItem(storageKey);
    return SORTS.some((s) => s.value === saved) ? (saved as AlbumSort) : "title";
  });
  const setSort = (value: AlbumSort) => {
    setSortState(value);
    safeStorage.setItem(storageKey, value);
  };
  const albums = useInfiniteQuery({
    queryKey: queryKeys.albums(sort),
    queryFn: ({ pageParam }) => albumsApi.list({ sort, limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = albums.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div className="grid min-w-0 gap-5">
      <div className="flex items-center gap-2">
        <Label htmlFor="album-sort" className="text-sm text-muted-foreground">
          Sort by
        </Label>
        <SelectField id="album-sort" className="w-44" value={sort} onValueChange={setSort} options={SORTS} />
      </div>
      {albums.isPending ? (
        <CardGridSkeleton />
      ) : albums.isError ? (
        <ErrorState error={albums.error} title="Couldn’t load albums" onRetry={() => void albums.refetch()} />
      ) : items.length === 0 ? (
        <EmptyLibrary what="albums" />
      ) : (
        <>
          <div className={CARD_GRID} role="list" aria-label="Albums">
            {items.map((album, i) => (
              <div role="listitem" key={album.id} className="min-w-0">
                <AlbumCard album={album} priority={i < 6} />
              </div>
            ))}
          </div>
          <LoadMore hasMore={Boolean(albums.hasNextPage)} loading={albums.isFetchingNextPage} onLoad={() => void albums.fetchNextPage()} label="Load more albums" />
        </>
      )}
    </div>
  );
}

export function ArtistsBrowser() {
  const artists = useInfiniteQuery({
    queryKey: queryKeys.artists,
    queryFn: ({ pageParam }) => artistsApi.list({ limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = artists.data?.pages.flatMap((p) => p.items) ?? [];
  if (artists.isPending) return <CardGridSkeleton round />;
  if (artists.isError) return <ErrorState error={artists.error} title="Couldn’t load artists" onRetry={() => void artists.refetch()} />;
  if (items.length === 0) {
    return <EmptyState icon={Mic2} title="No artists yet" description="Artists appear once your library has been scanned." />;
  }
  return (
    <div className="grid min-w-0 gap-5">
      <div className={CARD_GRID} role="list" aria-label="Artists">
        {items.map((artist) => (
          <div role="listitem" key={artist.id} className="min-w-0">
            <ArtistCard artist={artist} />
          </div>
        ))}
      </div>
      <LoadMore hasMore={Boolean(artists.hasNextPage)} loading={artists.isFetchingNextPage} onLoad={() => void artists.fetchNextPage()} label="Load more artists" />
    </div>
  );
}
