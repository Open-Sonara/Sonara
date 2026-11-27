"use client";

import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Mic2 } from "lucide-react";
import { useState } from "react";
import { AlbumCard, CARD_GRID } from "@/components/library/cards";
import { CollectionActions } from "@/components/library/collection-actions";
import { TrackList } from "@/components/library/track-list";
import { Artwork } from "@/components/player/artwork";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { artistsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Album } from "@/lib/api/types";

function AlbumSection({ title, albums }: { title: string; albums: Album[] }) {
  if (albums.length === 0) return null;
  return (
    <section aria-label={title} className="grid min-w-0 gap-4">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      <div className={CARD_GRID} role="list">
        {albums.map((album) => (
          <div role="listitem" key={album.id} className="min-w-0">
            <AlbumCard album={album} />
          </div>
        ))}
      </div>
    </section>
  );
}

export default function ArtistPage() {
  const { id } = useParams<{ id: string }>();
  const query = useQuery({ queryKey: queryKeys.artist(id), queryFn: () => artistsApi.get(id) });
  const [bioOpen, setBioOpen] = useState(false);

  if (query.isPending) {
    return (
      <div className="grid gap-6 pt-6" aria-hidden>
        <div className="flex items-end gap-6">
          <Skeleton className="size-40 rounded-full" />
          <div className="grid flex-1 gap-3">
            <Skeleton className="h-10 w-1/2" />
            <Skeleton className="h-4 w-1/3" />
          </div>
        </div>
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (query.isError) {
    const missing = isApiError(query.error) && query.error.status === 404;
    return (
      <div className="pt-8">
        <ErrorState error={query.error} title={missing ? "This artist isn’t in your library" : "Couldn’t load this artist"} onRetry={missing ? undefined : () => void query.refetch()} />
      </div>
    );
  }

  const artist = query.data;
  const context = { type: "artist", id: artist.id };

  return (
    <div className="grid min-w-0 gap-8 pt-6">
      <header className="grid gap-6">
        <div className="flex min-w-0 flex-col gap-6 sm:flex-row sm:items-end">
          {artist.artwork_url ? (
            <Artwork src={artist.artwork_url} size={512} className="size-40 shadow-xl md:size-48" rounded="rounded-full" sizes="192px" priority />
          ) : (
            <div className="grid size-40 place-items-center rounded-full bg-muted text-muted-foreground md:size-48" aria-hidden>
              <Mic2 className="size-12" strokeWidth={1.5} />
            </div>
          )}
          <div className="grid min-w-0 gap-2">
            <p className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">Artist</p>
            <h1 className="break-words text-3xl font-semibold tracking-[-0.03em] md:text-5xl">{artist.name}</h1>
            <p className="text-sm text-muted-foreground">
              {artist.album_count} album{artist.album_count === 1 ? "" : "s"} · {artist.track_count} track{artist.track_count === 1 ? "" : "s"}
            </p>
          </div>
        </div>
        <CollectionActions
          tracks={artist.tracks}
          context={context}
          label={artist.name}
          favorite={{ type: "artist", id: artist.id }}
          addPayload={{ artist_id: artist.id }}
        />
        {artist.biography && (
          <div className="grid max-w-3xl gap-1">
            <p className={bioOpen ? "whitespace-pre-line text-sm text-muted-foreground" : "line-clamp-3 whitespace-pre-line text-sm text-muted-foreground"}>
              {artist.biography}
            </p>
            <button type="button" className="justify-self-start rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring" onClick={() => setBioOpen((v) => !v)} aria-expanded={bioOpen}>
              {bioOpen ? "Show less" : "Read more"}
            </button>
          </div>
        )}
      </header>

      {artist.tracks.length > 0 ? (
        <section aria-label="Latest tracks" className="grid min-w-0 gap-3">
          <h2 className="text-lg font-semibold tracking-tight">Latest tracks</h2>
          <TrackList tracks={artist.tracks} context={context} label="Latest tracks" showAlbum showArtwork numbering="index" />
        </section>
      ) : (
        <EmptyState icon={Mic2} title="No tracks for this artist" />
      )}
      <AlbumSection title="Albums" albums={artist.albums} />
      <AlbumSection title="Appears on" albums={artist.appears_on} />
    </div>
  );
}
