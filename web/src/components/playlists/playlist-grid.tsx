"use client";

import Link from "next/link";
import { Heart, ListMusic, Plus, Sparkles } from "lucide-react";
import { CARD_GRID, CardGridSkeleton } from "@/components/library/cards";
import { Mosaic, Artwork } from "@/components/player/artwork";
import { NewBlendLink } from "@/components/blend/new-blend-link";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/states";
import type { Playlist } from "@/lib/api/types";
import { formatLongDuration } from "@/lib/library/track-mapping";
import { useCanCreatePlaylists, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { groupPlaylists, personName } from "@/lib/playlists/sharing";
import { useDialogStore } from "@/stores/dialog-store";

export function PlaylistCover({ playlist, className, size = 256, card = false }: { playlist: Pick<Playlist, "artwork_url" | "cover_urls">; className?: string; size?: 256 | 512; /** On a card (theme components style its artwork). */ card?: boolean }) {
  const dataAttrs = card ? { "data-card-art": "" } : undefined;
  if (playlist.artwork_url) return <Artwork src={playlist.artwork_url} size={size} className={className} rounded="rounded-lg" sizes="256px" dataAttrs={dataAttrs} />;
  if (playlist.cover_urls.length > 0) return <Mosaic urls={playlist.cover_urls} className={className} rounded="rounded-lg" size={size} dataAttrs={dataAttrs} />;
  return (
    <div className={`grid place-items-center overflow-hidden rounded-lg bg-muted text-muted-foreground ${className ?? ""}`} aria-hidden {...dataAttrs}>
      <ListMusic className="size-1/3" strokeWidth={1.5} />
    </div>
  );
}

export function PlaylistCard({ playlist }: { playlist: Playlist }) {
  return (
    <article className="group relative grid min-w-0 content-start gap-2" data-testid="playlist-card" data-card="playlist">
      <div data-card-media>
        <PlaylistCover playlist={playlist} className="aspect-square w-full" card />
      </div>
      <div className="grid min-w-0 gap-0.5" data-card-titles>
        <Link
          href={`/playlists/${playlist.id}`}
          className="truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {playlist.name}
        </Link>
        <span className="truncate text-xs text-muted-foreground">
          {playlist.collaborative ? "Collaborative · " : ""}
          {playlist.is_owner ? "" : `By ${personName(playlist.owner)} · `}
          {playlist.entry_count} track{playlist.entry_count === 1 ? "" : "s"}
          {playlist.duration_ms > 0 ? ` · ${formatLongDuration(playlist.duration_ms)}` : ""}
        </span>
      </div>
    </article>
  );
}

function Section({ title, playlists, testId }: { title: string; playlists: Playlist[]; testId: string }) {
  if (playlists.length === 0) return null;
  return (
    <section className="grid min-w-0 gap-3" aria-label={title} data-testid={testId}>
      <h2 className="text-base font-semibold tracking-tight">{title}</h2>
      <div className={CARD_GRID} role="list" aria-label={title}>
        {playlists.map((playlist) => (
          <div role="listitem" key={playlist.id} className="min-w-0">
            <PlaylistCard playlist={playlist} />
          </div>
        ))}
      </div>
    </section>
  );
}

/** Liked Songs + your playlists, then playlists shared with you, then others' public ones. */
export function PlaylistGrid() {
  const index = usePlaylistsIndex();
  const canCreate = useCanCreatePlaylists();
  const open = useDialogStore((s) => s.open);
  if (index.isPending) return <CardGridSkeleton count={6} />;
  if (index.isError) return <ErrorState error={index.error} title="Couldn’t load playlists" onRetry={() => void index.refetch()} />;
  const { playlists, liked_count } = index.data;
  const { own, shared, others } = groupPlaylists(playlists);
  return (
    <div className="grid min-w-0 gap-5">
      {canCreate && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => open({ kind: "create-playlist", folderId: null, seed: null })}>
            <Plus aria-hidden /> New playlist
          </Button>
          <Button asChild variant="outline">
            <Link href="/smart-playlists/new">
              <Sparkles aria-hidden /> New smart playlist
            </Link>
          </Button>
          <NewBlendLink variant="outline" />
        </div>
      )}
      <div className={CARD_GRID} role="list" aria-label="Playlists">
        <div role="listitem" className="min-w-0">
          <article className="group relative grid min-w-0 content-start gap-2" data-card="playlist">
            <div data-card-media>
              <div className="grid aspect-square w-full place-items-center overflow-hidden rounded-lg bg-[linear-gradient(135deg,color-mix(in_oklab,var(--brand)_70%,black),color-mix(in_oklab,var(--brand)_25%,transparent))] text-brand-foreground" aria-hidden data-card-art>
                <Heart className="size-1/3" fill="currentColor" />
              </div>
            </div>
            <div className="grid gap-0.5" data-card-titles>
              <Link href="/liked" className="truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                Liked Songs
              </Link>
              <span className="text-xs text-muted-foreground">
                {liked_count} track{liked_count === 1 ? "" : "s"}
              </span>
            </div>
          </article>
        </div>
        {own.map((playlist) => (
          <div role="listitem" key={playlist.id} className="min-w-0">
            <PlaylistCard playlist={playlist} />
          </div>
        ))}
      </div>
      <Section title="Shared with you" playlists={shared} testId="playlists-shared" />
      <Section title="From others" playlists={others} testId="playlists-others" />
      {playlists.length === 0 && (
        <EmptyState
          icon={ListMusic}
          title="No playlists yet"
          description={canCreate ? "Create one here, or use “Add to playlist” from any track, album or artist." : "Your role doesn’t include creating playlists."}
        />
      )}
    </div>
  );
}
