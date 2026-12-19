"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Disc3, ImageOff, ImageUp, Merge, Mic2, PencilLine, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { AlbumCompletenessPanel } from "@/components/collections/album-completeness";
import { MonitorReleaseButton } from "@/components/collections/monitor-release";
import { ReleaseWatchPanel } from "@/components/watch/release/release-watch-panel";
import { YourListeningLink } from "@/components/insights/w2/your-listening-link";
import { CollectionActions } from "@/components/library/collection-actions";
import type { MenuKit } from "@/components/library/menu-kit";
import { OfflineToggle } from "@/components/offline/offline";
import { QualityBadge, paletteStyle, usePageTint } from "@/components/library/quality-badge";
import { headerArt } from "@/lib/theme/header-art";
import { ModuleSlot } from "@/components/modules/slots";
import { TrackRow } from "@/components/library/track-list";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "@/components/library/track-selection";
import { AlbumEditorDialog, ALBUM_TYPE_LABELS, useArtworkActions } from "@/components/metadata/entity-editors";
import { GenreChips } from "@/components/metadata/genre-chips";
import { ModuleFields } from "@/components/modules/extension-surfaces";
import { MergeDialog } from "@/components/metadata/merge-dialog";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Artwork } from "@/components/player/artwork";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { MoveToBinDialog, useCanTrash } from "@/components/vault/recovery/trash-action";
import { albumsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AlbumDetail, AlbumType } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { formatLongDuration, groupByDisc, totalDurationMs } from "@/lib/library/track-mapping";
import { formatDate } from "@/lib/utils/format";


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

  return <AlbumBody album={query.data} />;
}

function AlbumBody({ album }: { album: AlbumDetail }) {
  const canEdit = useCanEditMetadata();
  const order = useMemo(() => album.tracks.map((t) => t.id), [album.tracks]);
  const selection = useTrackSelection(order);
  const [editing, setEditing] = useState(false);
  const [merging, setMerging] = useState(false);
  const canTrash = useCanTrash() && album.tracks.length > 0;
  const [trashing, setTrashing] = useState(false);
  const router = useRouter();
  const artwork = useArtworkActions("album", album.id, canEdit);
  const genres = useMemo(() => {
    const seen = new Map<string, { id: string; name: string }>();
    for (const t of album.tracks) for (const g of t.genres ?? []) if (!seen.has(g.id)) seen.set(g.id, g);
    return [...seen.values()];
  }, [album.tracks]);
  const discs = groupByDisc(album.tracks);
  const multiDisc = discs.length > 1;
  const appearances = album.appearances ?? [];
  const appearing = useMemo(() => (album.appearances ?? []).map((a) => a.track), [album.appearances]);
  const everything = useMemo(() => [...album.tracks, ...appearing], [album.tracks, appearing]);
  const duration = totalDurationMs(everything);
  const typeLabel = album.compilation ? "Compilation" : (ALBUM_TYPE_LABELS[(album.album_type ?? "album") as AlbumType] ?? "Album");
  const context = { type: "album", id: album.id };

  return (
    <div className="grid min-w-0 gap-6" style={paletteStyle(album.artwork_colors)}>
      <header className="grid gap-6 pb-2 pt-6" {...headerArt(album.artwork_url)}>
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
                · {album.tracks.length} track{album.tracks.length === 1 ? "" : "s"}
                {appearances.length > 0 && ` and ${appearances.length} from other albums`}, {formatLongDuration(duration)}
              </span>
            </p>
            <GenreChips genres={genres} max={6} />
            <div className="flex flex-wrap items-center gap-2">
              <QualityBadge formats={album.tracks.flatMap((t) => (t.format ? [t.format] : []))} />
              {(album.label || album.release_date) && (
                <span className="text-xs text-muted-foreground">
                  {[album.release_date ? formatDate(album.release_date) : null, album.label].filter(Boolean).join(" · ")}
                </span>
              )}
            </div>
          </div>
        </div>
        <OfflineToggle kind="album" id={album.id} name={album.title} artworkUrl={album.artwork_url} loadTracks={async () => everything} />
        <CollectionActions
          tracks={everything}
          context={context}
          label={album.title}
          favorite={{ type: "album", id: album.id }}
          addPayload={{ album_id: album.id }}
          moduleTarget={{ type: "album", id: album.id }}
          extraButtons={
            <>
              <MonitorReleaseButton albumId={album.id} title={album.title} />
              <YourListeningLink kind="album" id={album.id} className="h-11 rounded-full px-4" />
              {canEdit && (
                <Button variant="outline" className="h-11 rounded-full px-4" onClick={() => setEditing(true)}>
                  <PencilLine aria-hidden /> Edit album
                </Button>
              )}
            </>
          }
          extraMenu={
            album.artist || canEdit || canTrash ? (kit: MenuKit) => (
              <>
                {album.artist && (
                  <kit.Item asChild>
                    <Link href={`/artists/${album.artist.id}`}>
                      <Mic2 aria-hidden /> Go to artist
                    </Link>
                  </kit.Item>
                )}
                {canEdit && (
                  <>
                    <kit.Item disabled={artwork.busy} onSelect={() => artwork.choose()}>
                      <ImageUp aria-hidden /> Change cover…
                    </kit.Item>
                    {artwork.custom && (
                      <kit.Item disabled={artwork.busy} onSelect={() => artwork.reset()}>
                        <ImageOff aria-hidden /> Use cover from files
                      </kit.Item>
                    )}
                    <kit.Item onSelect={() => setMerging(true)}>
                      <Merge aria-hidden /> Merge albums…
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
          <MoveToBinDialog entityType="album" ids={[album.id]} label={album.title} open={trashing} onOpenChange={setTrashing} onMoved={() => router.push("/albums")} />
        )}
      </header>
      <ModuleSlot slot="album.header" context={{ album_id: album.id }} />

      <section aria-label="Tracks" className="grid min-w-0 gap-4">
        {canEdit && <SelectionToolbar selection={selection} tracks={album.tracks} total={album.tracks.length} />}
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
                    selected={canEdit && selection.isSelected(track.id)}
                    leading={canEdit ? <SelectCheckbox selection={selection} id={track.id} label={track.title} /> : undefined}
                  />
                );
              })}
            </div>
          </div>
        ))}
      </section>
      {appearances.length > 0 && (
        <section aria-labelledby="album-appearances-title" className="grid min-w-0 gap-2" data-testid="album-appearances">
          <div className="grid gap-1 px-2">
            <h2 id="album-appearances-title" className="text-base font-semibold">
              Also on this album
            </h2>
            <p className="text-sm text-muted-foreground text-pretty">The same recordings as tracks of other albums: merging duplicates kept them here.</p>
          </div>
          <div role="list" aria-label="Also on this album" className="grid min-w-0 gap-0.5">
            {appearances.map((a, i) => (
              <TrackRow key={a.track.id} track={a.track} number={a.track_number ?? i + 1} showAlbum onPlay={() => playTracks(appearing, i, { context })} />
            ))}
          </div>
        </section>
      )}
      <ReleaseWatchPanel albumId={album.id} title={album.title} surface="album" />
      <AlbumCompletenessPanel albumId={album.id} />
      <ModuleFields entityType="album" entityId={album.id} />
      <ModuleSlot slot="album.footer" context={{ album_id: album.id }} />
      {canEdit && <AlbumEditorDialog album={album} open={editing} onOpenChange={setEditing} />}
      {canEdit && merging && <MergeDialog kind="album" current={{ id: album.id, name: album.title }} open onOpenChange={setMerging} />}
    </div>
  );
}
