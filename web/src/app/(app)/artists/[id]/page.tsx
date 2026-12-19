"use client";

import { useParams, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ImageOff, ImageUp, Merge, Mic2, PencilLine, Radio, Trash2 } from "lucide-react";
import { startRadio } from "@/components/discovery/radio";
import { RelatedArtists } from "@/components/discovery/related-artists";
import { ArtistVersions } from "@/components/versions/version-pages";
import { FollowButton } from "@/components/discovery/follow-button";
import { MonitorArtistButton } from "@/components/collections/monitor-artist";
import { ArtistWatchPanel } from "@/components/watch/artist/artist-watch-panel";
import { ActivityFeed } from "@/components/watch/center/activity";
import { ModuleFields } from "@/components/modules/extension-surfaces";
import { ModuleSlot } from "@/components/modules/slots";
import { ArtistHistoryLink } from "@/components/timemachine/artists/artist-history-link";
import { headerArt } from "@/lib/theme/header-art";
import { useState } from "react";
import { YourListeningLink } from "@/components/insights/w2/your-listening-link";
import { ArtistDiscography } from "@/components/collections/discography";
import { AlbumCard, CARD_GRID } from "@/components/library/cards";
import { CollectionActions } from "@/components/library/collection-actions";
import type { MenuKit } from "@/components/library/menu-kit";
import { TrackList } from "@/components/library/track-list";
import { ArtistEditorDialog, useArtworkActions } from "@/components/metadata/entity-editors";
import { MergeDialog } from "@/components/metadata/merge-dialog";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { MoveToBinDialog, useCanTrash } from "@/components/vault/recovery/trash-action";
import { artistsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Album, ArtistDetail } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canUseWatch } from "@/lib/watch/nav";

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

  return <ArtistBody artist={query.data} />;
}

function ArtistBody({ artist }: { artist: ArtistDetail }) {
  const [bioOpen, setBioOpen] = useState(false);
  const canEdit = useCanEditMetadata();
  const [editing, setEditing] = useState(false);
  const [merging, setMerging] = useState(false);
  const canTrash = useCanTrash() && artist.track_count > 0;
  const [trashing, setTrashing] = useState(false);
  const router = useRouter();
  const watch = canUseWatch(useCurrentUser());
  const artwork = useArtworkActions("artist", artist.id, canEdit);
  const context = { type: "artist", id: artist.id };

  return (
    <div className="grid min-w-0 gap-8 pt-6">
      <header className="grid gap-6" {...headerArt(artist.artwork_url)}>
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
          moduleTarget={{ type: "artist", id: artist.id }}
          extraButtons={
            <>
              <FollowButton artistId={artist.id} name={artist.name} />
              <MonitorArtistButton artistId={artist.id} name={artist.name} />
              <Button variant="outline" className="h-11 rounded-full px-4" onClick={() => void startRadio("artist", artist.id, artist.name)} disabled={artist.track_count === 0}>
                <Radio aria-hidden /> Start radio
              </Button>
              <ArtistHistoryLink artistId={artist.id} />
              <YourListeningLink kind="artist" id={artist.id} className="h-11 rounded-full px-4" />
              {canEdit && (
                <Button variant="outline" className="h-11 rounded-full px-4" onClick={() => setEditing(true)}>
                  <PencilLine aria-hidden /> Edit artist
                </Button>
              )}
            </>
          }
          extraMenu={
            canEdit || canTrash ? (kit: MenuKit) => (
              <>
                {canEdit && (
                  <>
                    <kit.Item disabled={artwork.busy} onSelect={() => artwork.choose()}>
                      <ImageUp aria-hidden /> Change picture…
                    </kit.Item>
                    {artwork.custom && (
                      <kit.Item disabled={artwork.busy} onSelect={() => artwork.reset()}>
                        <ImageOff aria-hidden /> Use picture from files
                      </kit.Item>
                    )}
                    <kit.Item onSelect={() => setMerging(true)}>
                      <Merge aria-hidden /> Merge artists…
                    </kit.Item>
                  </>
                )}
                {canTrash && (
                  <kit.Item onSelect={() => setTrashing(true)}>
                    <Trash2 aria-hidden /> Move to recycle bin…
                  </kit.Item>
                )}
              </>
            ) : undefined
          }
        />
        {canEdit && artwork.input}
        {canTrash && (
          <MoveToBinDialog entityType="artist" ids={[artist.id]} label={artist.name} open={trashing} onOpenChange={setTrashing} onMoved={() => router.push("/artists")} />
        )}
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
      <ModuleSlot slot="artist.header" context={{ artist_id: artist.id }} />

      {/* Phase 35: the Discography view loads only when it's opened (Radix unmounts inactive tabs). */}
      <Tabs defaultValue="overview" className="min-w-0 gap-6">
        <TabsList aria-label="Artist views" className="h-10">
          <TabsTrigger value="overview" className="h-9 px-4" data-testid="artist-tab-overview">
            Overview
          </TabsTrigger>
          <TabsTrigger value="discography" className="h-9 px-4" data-testid="artist-tab-discography">
            Discography
          </TabsTrigger>
          {watch && (
            <TabsTrigger value="activity" className="h-9 px-4" data-testid="artist-tab-activity">
              Activity
            </TabsTrigger>
          )}
        </TabsList>
        <TabsContent value="overview" className="grid min-w-0 gap-8 text-base">
          {artist.tracks.length > 0 ? (
            <section aria-label="Latest tracks" className="grid min-w-0 gap-3">
              <h2 className="text-lg font-semibold tracking-tight">Latest tracks</h2>
              <TrackList tracks={artist.tracks} context={context} label="Latest tracks" showAlbum showArtwork numbering="index" />
            </section>
          ) : (
            <EmptyState icon={Mic2} title="No tracks for this artist" />
          )}
          <AlbumSection title="Albums" albums={artist.albums} />
          <ArtistWatchPanel artistId={artist.id} name={artist.name} />
          <ArtistVersions artistId={artist.id} name={artist.name} />
          <ModuleFields entityType="artist" entityId={artist.id} />
          <RelatedArtists artistId={artist.id} />
          <AlbumSection title="Appears on" albums={artist.appears_on} />
        </TabsContent>
        <TabsContent value="discography" className="min-w-0 text-base">
          <ArtistDiscography artistId={artist.id} />
        </TabsContent>
        {/* Phase 37: your Watch activity about this artist (your history and catalog changes), loaded when opened. */}
        {watch && (
          <TabsContent value="activity" className="min-w-0 text-base">
            <ActivityFeed fixed={{ artist_id: artist.id }} embedded />
          </TabsContent>
        )}
      </Tabs>
      <ModuleSlot slot="artist.footer" context={{ artist_id: artist.id }} />
      {canEdit && <ArtistEditorDialog artist={artist} open={editing} onOpenChange={setEditing} />}
      {canEdit && merging && <MergeDialog kind="artist" current={{ id: artist.id, name: artist.name }} open onOpenChange={setMerging} />}
    </div>
  );
}
