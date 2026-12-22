"use client";

import { useRouter } from "next/navigation";
import { AudioLines, AudioWaveform, ChartGantt, Check, Clapperboard, Fingerprint, Disc3, EyeOff, GitBranch, Radio, Scissors, ScrollText, Heart, ListEnd, ListMusic, ListStart, Mic2, PencilLine, Plus, SlidersHorizontal, Star, Tags } from "lucide-react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { recognitionApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack } from "@/lib/api/types";
import { addTracksToQueue, playNextTracks } from "@/lib/library/play";
import { RATING_VALUES, ratingLabel } from "@/lib/library/ratings";
import { isPlayable } from "@/lib/library/track-mapping";
import { startRadio, useHideFromRecommendations } from "@/components/discovery/radio";
import { useRateTrack } from "./star-rating";
import { useToggleTrackLike } from "@/lib/library/use-likes";
import { useAddToPlaylist, useCanCreatePlaylists, usePlaylistsIndex, type AddPayload } from "@/lib/library/use-playlists";
import { useAuth } from "@/lib/auth/auth-provider";
import { addablePlaylists } from "@/lib/playlists/sharing";
import { hasPermission } from "@/lib/auth/permissions";
import { useDialogStore } from "@/stores/dialog-store";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { useEqDialogStore } from "@/stores/eq-dialog-store";
import { useLyricsChangeStore } from "@/stores/lyrics-change-store";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { useTrackLiked } from "@/stores/likes-store";
import type { MenuKit } from "./menu-kit";
import { usePlaySource } from "./play-source-scope";
import { ModuleActionItems } from "@/components/modules/module-action-items";
import { FlowRunItems } from "@/components/flow/run-menu";
import { useSplitTrack } from "@/components/compilations/use-split-track";
import { useCompilationOptions } from "@/components/compilations/use-compilation-options";
import { StorageMenuItems } from "@/components/storage/storage-menu";
import { StreamCacheMenuItem } from "@/components/offline/stream-cache";
import { canMakeTimelines, newTimelineHref } from "@/lib/viz-app/timelines/links";

/** Menu items: "New playlist…" plus the user’s own playlists. */
export function AddToPlaylistItems({ kit, payload, label }: { kit: MenuKit; payload: AddPayload; label?: string }) {
  const playlists = usePlaylistsIndex();
  const add = useAddToPlaylist();
  const canCreate = useCanCreatePlaylists();
  const open = useDialogStore((s) => s.open);
  // Source-managed playlists mirror a subscription and can’t take manual additions.
  // Own and collaborative playlists that take manual additions (the server's access says which).
  const own = addablePlaylists(playlists.data?.playlists ?? [], payload.playlist_id);
  return (
    <>
        {canCreate && (
          <kit.Item
            onSelect={() =>
              open({
                kind: "create-playlist",
                folderId: null,
                seed: { trackIds: payload.track_ids, albumId: payload.album_id, artistId: payload.artist_id, label },
              })
            }
          >
            <Plus aria-hidden /> New playlist…
          </kit.Item>
        )}
        {canCreate && <kit.Separator />}
        {playlists.isPending ? (
          <kit.Label className="font-normal text-muted-foreground">Loading playlists…</kit.Label>
        ) : own.length === 0 ? (
          <kit.Label className="font-normal text-muted-foreground">No playlists yet</kit.Label>
        ) : (
          own.map((playlist) => (
            <kit.Item key={playlist.id} onSelect={() => void add(playlist, payload)}>
              <span className="truncate">{playlist.name}</span>
            </kit.Item>
          ))
        )}
    </>
  );
}

/** "Add to playlist ▸" submenu; on narrow screens a menu item that opens a dialog (a submenu would run off the screen). */
export function AddToPlaylistSub({ kit, payload, label, disabled }: { kit: MenuKit; payload: AddPayload; label?: string; disabled?: boolean }) {
  const narrow = useMediaQuery("(max-width: 639px)");
  const openDialog = useDialogStore((s) => s.open);
  if (narrow) {
    return (
      <kit.Item disabled={disabled} onSelect={() => openDialog({ kind: "add-to-playlist", payload, label })}>
        <ListMusic aria-hidden /> Add to playlist…
      </kit.Item>
    );
  }
  return (
    <kit.Sub>
      <kit.SubTrigger disabled={disabled}>
        <ListMusic aria-hidden /> Add to playlist
      </kit.SubTrigger>
      <kit.SubContent className="max-h-80 w-60 overflow-y-auto">
        <AddToPlaylistItems kit={kit} payload={payload} label={label} />
      </kit.SubContent>
    </kit.Sub>
  );
}

/** Queues one track for recognition and offers a way to the recognition page. */
export async function recognizeTrack(track: Pick<ApiTrack, "id" | "title">, open: () => void): Promise<void> {
  try {
    await recognitionApi.queue({ track_ids: [track.id] });
    toast.success(`“${track.title}” is queued for recognition.`, {
      description: "Results appear on the recognition page.",
      action: { label: "Open", onClick: open },
    });
  } catch (error) {
    toast.error(errorMessage(error, "Couldn’t queue that track for recognition."));
  }
}

/** Actions for one track, shared by the row's "More" button and right-click menu. */
export function TrackMenuItems({ kit, track, extra, inQueue = false }: { kit: MenuKit; track: ApiTrack; extra?: ReactNode; inQueue?: boolean }) {
  const router = useRouter();
  const liked = useTrackLiked(track.id, track.liked ?? false);
  const toggleLike = useToggleTrackLike();
  const playable = isPlayable(track);
  const playSource = usePlaySource();
  const { user } = useAuth();
  const canEdit = hasPermission(user, "metadata.edit");
  const openMetadata = useMetadataDialogStore((s) => s.open);
  const openLyricsChooser = useLyricsChangeStore((s) => s.openChooser);
  const openEq = useEqDialogStore((s) => s.show);
  const canStream = hasPermission(user, "library.stream");
  const rate = useRateTrack();
  const hide = useHideFromRecommendations();
  const genres = track.genres ?? [];
  const canImport = hasPermission(user, "imports.create");
  const split = useSplitTrack();
  // Settings → Compilations can turn the importer off; then the menu doesn’t offer it.
  const compilationsOn = useCompilationOptions().data?.enabled !== false;
  return (
    <>
      {/* In the queue, its own menu moves the entry instead of adding another copy. */}
      {!inQueue && (
        <>
          <kit.Item disabled={!playable} onSelect={() => playNextTracks([track], playSource())}>
            <ListStart aria-hidden /> Play next
          </kit.Item>
          <kit.Item disabled={!playable} onSelect={() => addTracksToQueue([track], playSource())}>
            <ListEnd aria-hidden /> Add to queue
          </kit.Item>
        </>
      )}
      <AddToPlaylistSub kit={kit} payload={{ track_ids: [track.id] }} label={track.title} />
      <kit.Item disabled={!playable} onSelect={() => void startRadio("track", track.id, track.title)}>
        <Radio aria-hidden /> Start radio
      </kit.Item>
      <kit.Separator />
      {track.album && (
        <kit.Item onSelect={() => router.push(`/albums/${track.album!.id}`)}>
          <Disc3 aria-hidden /> Go to album
        </kit.Item>
      )}
      {track.artists.length === 1 ? (
        <kit.Item onSelect={() => router.push(`/artists/${track.artists[0].id}`)}>
          <Mic2 aria-hidden /> Go to artist
        </kit.Item>
      ) : track.artists.length > 1 ? (
        <kit.Sub>
          <kit.SubTrigger>
            <Mic2 aria-hidden /> Go to artist
          </kit.SubTrigger>
          <kit.SubContent>
            {track.artists.map((artist) => (
              <kit.Item key={artist.id} onSelect={() => router.push(`/artists/${artist.id}`)}>
                {artist.name}
              </kit.Item>
            ))}
          </kit.SubContent>
        </kit.Sub>
      ) : null}
      {genres.length === 1 ? (
        <kit.Item onSelect={() => router.push(`/genres/${genres[0].id}`)}>
          <Tags aria-hidden /> Go to {genres[0].name}
        </kit.Item>
      ) : genres.length > 1 ? (
        <kit.Sub>
          <kit.SubTrigger>
            <Tags aria-hidden /> Go to genre
          </kit.SubTrigger>
          <kit.SubContent>
            {genres.map((genre) => (
              <kit.Item key={genre.id} onSelect={() => router.push(`/genres/${genre.id}`)}>
                {genre.name}
              </kit.Item>
            ))}
          </kit.SubContent>
        </kit.Sub>
      ) : null}
      <kit.Separator />
      <kit.Item onSelect={() => void toggleLike(track.id, !liked)}>
        <Heart aria-hidden fill={liked ? "currentColor" : "none"} /> {liked ? "Remove from Liked Songs" : "Add to Liked Songs"}
      </kit.Item>
      <kit.Sub>
        <kit.SubTrigger>
          <Star aria-hidden /> {track.rating ? `Rated ${ratingLabel(track.rating).toLowerCase()}` : "Rate"}
        </kit.SubTrigger>
        <kit.SubContent className="w-auto min-w-0">
          {RATING_VALUES.map((value) => (
            <kit.Item key={value} onSelect={() => rate(track.id, value)}>
              <span className="flex items-center gap-0.5" aria-hidden>
                {RATING_VALUES.map((v) => (
                  <Star key={v} className={v <= value ? "size-3.5 fill-current text-brand" : "size-3.5 text-muted-foreground"} />
                ))}
              </span>
              <span className="sr-only">{ratingLabel(value)}</span>
              {track.rating === value && <Check className="ml-auto" aria-label="Current rating" />}
            </kit.Item>
          ))}
          {track.rating ? (
            <>
              <kit.Separator />
              <kit.Item onSelect={() => rate(track.id, null)}>Clear rating</kit.Item>
            </>
          ) : null}
        </kit.SubContent>
      </kit.Sub>
      <kit.Sub>
        <kit.SubTrigger>
          <EyeOff aria-hidden /> Don’t recommend
        </kit.SubTrigger>
        <kit.SubContent className="w-auto min-w-0 max-w-64">
          <kit.Item onSelect={() => void hide("track", track.id, `“${track.title}”`)}>This track</kit.Item>
          {track.artists.map((artist) => (
            <kit.Item key={artist.id} onSelect={() => void hide("artist", artist.id, artist.name)}>
              <span className="truncate">{artist.name}</span>
            </kit.Item>
          ))}
        </kit.SubContent>
      </kit.Sub>
      <kit.Separator />
      <kit.Item onSelect={() => router.push(`/tracks/${track.id}`)}>
        <GitBranch aria-hidden /> Versions and credits
      </kit.Item>
      <kit.Item onSelect={() => openMetadata({ kind: "analysis", trackId: track.id, title: track.title })}>
        <AudioWaveform aria-hidden /> Audio analysis
      </kit.Item>
      <kit.Item onSelect={() => openMetadata({ kind: "videos", trackId: track.id, title: track.title })}>
        <Clapperboard aria-hidden /> Videos…
      </kit.Item>
      {canStream && (
        <kit.Item onSelect={() => openEq({ trackId: track.id, title: track.title })}>
          <SlidersHorizontal aria-hidden /> Equalizer for this song…
        </kit.Item>
      )}
      {canMakeTimelines(user) && (
        <kit.Item onSelect={() => router.push(newTimelineHref(track.id))}>
          <ChartGantt aria-hidden /> Visualizer timeline…
        </kit.Item>
      )}
      <kit.Item onSelect={() => openMetadata({ kind: "identifiers", trackId: track.id, title: track.title })}>
        <Fingerprint aria-hidden /> Identifiers…
      </kit.Item>
      {canEdit && (
        <kit.Item onSelect={() => openMetadata({ kind: "edit-track", trackId: track.id, title: track.title })}>
          <PencilLine aria-hidden /> Edit details…
        </kit.Item>
      )}
      {canEdit && (
        <kit.Item onSelect={() => openLyricsChooser({ trackId: track.id, title: `${track.title} · ${track.artists.map((a) => a.name).join(", ")}` })}>
          <ScrollText aria-hidden /> Change lyrics…
        </kit.Item>
      )}
      {canEdit && (
        <kit.Item onSelect={() => void recognizeTrack(track, () => router.push("/library/recognition"))}>
          <AudioLines aria-hidden /> Recognize
        </kit.Item>
      )}
      {canImport && compilationsOn && !track.segment && (
        <kit.Item disabled={split.isPending} onSelect={() => split.mutate(track.id)}>
          <Scissors aria-hidden /> Split into tracks…
        </kit.Item>
      )}
      {playable && <StreamCacheMenuItem kit={kit} track={track} />}
      <StorageMenuItems kit={kit} target={{ type: "track", ids: [track.id], label: track.title }} />
      <ModuleActionItems kit={kit} targetType="track" ids={[track.id]} />
      <FlowRunItems kit={kit} entityType="track" entityId={track.id} />
      {extra}
    </>
  );
}
