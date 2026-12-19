"use client";

import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2, Mic2, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { albumsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Album, Artist } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";
import { usePlaySource } from "./play-source-scope";
import { toast } from "sonner";

export const CARD_GRID = "grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5";

/** Fetches an album (cached) and plays it from the top. */
export function usePlayAlbum() {
  const queryClient = useQueryClient();
  const playSource = usePlaySource();
  return async (albumId: string, options: { shuffle?: boolean } = {}) => {
    try {
      const album = await queryClient.fetchQuery({ queryKey: queryKeys.album(albumId), queryFn: () => albumsApi.get(albumId), staleTime: 60_000 });
      playTracks(album.tracks, 0, { context: { type: "album", id: albumId }, shuffle: options.shuffle, source: playSource() });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t load that album."));
    }
  };
}

export function AlbumCard({ album, priority = false }: { album: Album; priority?: boolean }) {
  const playAlbum = usePlayAlbum();
  const [busy, setBusy] = useState(false);
  return (
    <article
      className="group relative grid min-w-0 content-start gap-2"
      data-testid="album-card"
      data-card="album"
      draggable
      onDragStart={(e) => {
        e.dataTransfer.setData("application/x-sonara-album", album.id);
        e.dataTransfer.effectAllowed = "copy";
      }}
    >
      <div className="relative" data-card-media>
        <Artwork src={album.artwork_url} size={256} className="aspect-square w-full" rounded="rounded-lg" sizes="(min-width: 1280px) 20vw, (min-width: 640px) 30vw, 45vw" priority={priority} dataAttrs={{ "data-card-art": "" }} />
        <button
          type="button"
          aria-label={`Play ${album.title}`}
          data-card-play
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            await playAlbum(album.id);
            setBusy(false);
          }}
          className="absolute bottom-2 right-2 z-10 grid size-11 place-items-center rounded-full bg-brand text-brand-foreground opacity-0 shadow-lg outline-none transition-[opacity,transform] duration-200 hover:scale-105 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background group-hover:opacity-100 max-md:opacity-100 pointer-coarse:opacity-100"
        >
          {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4 translate-x-px" fill="currentColor" aria-hidden />}
        </button>
      </div>
      <div className="grid min-w-0 gap-0.5" data-card-titles>
        <Link
          href={`/albums/${album.id}`}
          className="truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
          title={album.title}
        >
          {album.title}
        </Link>
        <span className="truncate text-xs text-muted-foreground">
          {[album.artist?.name ?? (album.compilation ? "Various artists" : null), album.year].filter(Boolean).join(" · ") || "Unknown artist"}
        </span>
      </div>
    </article>
  );
}

export function ArtistCard({ artist }: { artist: Artist }) {
  return (
    <article className="group relative grid min-w-0 content-start justify-items-center gap-2 text-center" data-testid="artist-card" data-card="artist">
      <div className="w-full" data-card-media>
        {artist.artwork_url ? (
          <Artwork src={artist.artwork_url} size={256} className="aspect-square w-full" rounded="rounded-full" sizes="20vw" dataAttrs={{ "data-card-art": "" }} />
        ) : (
          <div className="grid aspect-square w-full place-items-center overflow-hidden rounded-full bg-muted text-muted-foreground" aria-hidden data-card-art>
            <Mic2 className="size-1/4" strokeWidth={1.5} />
          </div>
        )}
      </div>
      <div className="grid min-w-0 gap-0.5">
        <Link
          href={`/artists/${artist.id}`}
          className="truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {artist.name}
        </Link>
        <span className="text-xs text-muted-foreground">
          {artist.album_count > 0 ? `${artist.album_count} album${artist.album_count === 1 ? "" : "s"} · ` : ""}
          {artist.track_count} track{artist.track_count === 1 ? "" : "s"}
        </span>
      </div>
    </article>
  );
}

export function CardGridSkeleton({ count = 10, round = false }: { count?: number; round?: boolean }) {
  return (
    <div className={CARD_GRID} aria-hidden>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="grid gap-2">
          <Skeleton className={cn("aspect-square w-full", round ? "rounded-full" : "rounded-lg")} />
          <Skeleton className="h-4 w-3/4" />
          <Skeleton className="h-3 w-1/2" />
        </div>
      ))}
    </div>
  );
}

/**
 * Loads the next page when scrolled into view; the button remains as a
 * keyboard/screen-reader fallback.
 */
export function LoadMore({ hasMore, loading, onLoad, label = "Load more" }: { hasMore: boolean; loading: boolean; onLoad: () => void; label?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || !hasMore) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting) && !loading) onLoad();
      },
      { rootMargin: "600px 0px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasMore, loading, onLoad]);
  if (!hasMore) return null;
  return (
    <div ref={ref} className="flex justify-center py-4">
      <Button variant="outline" onClick={onLoad} disabled={loading}>
        {loading ? "Loading…" : label}
      </Button>
    </div>
  );
}
