"use client";

import { useRouter } from "next/navigation";
import { AudioWaveform, Disc3, Heart, ListEnd, ListMusic, ListStart, Mic2, PencilLine, Plus, Tags } from "lucide-react";
import type { ReactNode } from "react";
import type { ApiTrack } from "@/lib/api/types";
import { addTracksToQueue, playNextTracks } from "@/lib/library/play";
import { isPlayable } from "@/lib/library/track-mapping";
import { useToggleTrackLike } from "@/lib/library/use-likes";
import { useAddToPlaylist, useCanCreatePlaylists, usePlaylistsIndex, type AddPayload } from "@/lib/library/use-playlists";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDialogStore } from "@/stores/dialog-store";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { useTrackLiked } from "@/stores/likes-store";
import type { MenuKit } from "./menu-kit";

/** Menu items: "New playlist…" plus the user’s own playlists. */
export function AddToPlaylistItems({ kit, payload, label }: { kit: MenuKit; payload: AddPayload; label?: string }) {
  const playlists = usePlaylistsIndex();
  const add = useAddToPlaylist();
  const canCreate = useCanCreatePlaylists();
  const open = useDialogStore((s) => s.open);
  // Source-managed playlists mirror a subscription and can’t take manual additions.
  const own = (playlists.data?.playlists ?? []).filter((p) => p.is_owner && p.kind !== "source_managed" && p.id !== payload.playlist_id);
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

/** "Add to playlist ▸" submenu. */
export function AddToPlaylistSub({ kit, payload, label, disabled }: { kit: MenuKit; payload: AddPayload; label?: string; disabled?: boolean }) {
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

/** Actions for one track, shared by the row's "More" button and right-click menu. */
export function TrackMenuItems({ kit, track, extra }: { kit: MenuKit; track: ApiTrack; extra?: ReactNode }) {
  const router = useRouter();
  const liked = useTrackLiked(track.id, track.liked ?? false);
  const toggleLike = useToggleTrackLike();
  const playable = isPlayable(track);
  const { user } = useAuth();
  const canEdit = hasPermission(user, "metadata.edit");
  const openMetadata = useMetadataDialogStore((s) => s.open);
  const genres = track.genres ?? [];
  return (
    <>
      <kit.Item disabled={!playable} onSelect={() => playNextTracks([track])}>
        <ListStart aria-hidden /> Play next
      </kit.Item>
      <kit.Item disabled={!playable} onSelect={() => addTracksToQueue([track])}>
        <ListEnd aria-hidden /> Add to queue
      </kit.Item>
      <AddToPlaylistSub kit={kit} payload={{ track_ids: [track.id] }} label={track.title} />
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
      <kit.Separator />
      <kit.Item onSelect={() => openMetadata({ kind: "analysis", trackId: track.id, title: track.title })}>
        <AudioWaveform aria-hidden /> Audio analysis
      </kit.Item>
      {canEdit && (
        <kit.Item onSelect={() => openMetadata({ kind: "edit-track", trackId: track.id, title: track.title })}>
          <PencilLine aria-hidden /> Edit details…
        </kit.Item>
      )}
      {extra}
    </>
  );
}
