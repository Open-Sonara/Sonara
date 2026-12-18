"use client";

import { Heart, ListEnd, ListStart, MoreHorizontal, Pause, Play, Shuffle } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import type { ApiTrack, FavoriteType, ModuleTargetType } from "@/lib/api/types";
import { ModuleActionItems } from "@/components/modules/module-action-items";
import { FlowRunItems } from "@/components/flow/run-menu";
import { StorageMenuItems } from "@/components/storage/storage-menu";
import { addTracksToQueue, playNextTracks, playTracks } from "@/lib/library/play";
import { isPlayable } from "@/lib/library/track-mapping";
import { useFavoriteIds, useToggleFavorite } from "@/lib/library/use-likes";
import type { AddPayload } from "@/lib/library/use-playlists";
import type { PlaybackContext } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import { useState } from "react";
import { dropdownKit, type MenuKit } from "./menu-kit";
import { MenuSheet, sheetKit, usePhone } from "./menu-sheet";
import { usePlaySource } from "./play-source-scope";
import { AddToPlaylistSub } from "./track-menu";

/**
 * Play / Shuffle / Like / More for an album, artist or playlist header.
 */
export function CollectionActions({
  tracks,
  context,
  label,
  favorite,
  addPayload,
  extraMenu,
  extraButtons,
  disabled,
  onPlay,
  moduleTarget,
}: {
  tracks: ApiTrack[];
  context: PlaybackContext;
  label: string;
  favorite?: { type: Exclude<FavoriteType, "track">; id: string };
  addPayload?: AddPayload;
  /** More rows for the menu, built with the kit it's shown in (a dropdown, or a bottom sheet on phones). */
  extraMenu?: ReactNode | ((kit: MenuKit) => ReactNode);
  extraButtons?: ReactNode;
  disabled?: boolean;
  /** Overrides Play/Shuffle (e.g. to load a long playlist first). */
  onPlay?: (shuffle: boolean) => void;
  /** Where module context actions and manual workflows (Phase 29, "Run workflow") apply: album, artist or playlist menus. */
  moduleTarget?: { type: ModuleTargetType; id: string };
}) {
  const playable = tracks.some(isPlayable);
  const ids = favorite ? [favorite.id] : [];
  const favorites = useFavoriteIds((favorite?.type ?? "album") as Exclude<FavoriteType, "track">, ids);
  const toggleFavorite = useToggleFavorite((favorite?.type ?? "album") as Exclude<FavoriteType, "track">, ids);
  const liked = favorite ? Boolean(favorites.data?.has(favorite.id)) : false;
  const cannotPlay = disabled || !playable;
  const playSource = usePlaySource();
  // This collection is what the queue holds: Play continues where the listener is (its track and position) instead of
  // starting over, and pauses while it plays. Shuffle always starts afresh.
  const current = usePlayerStore((s) => (s.queue.length > 0 ? s.context : null));
  const playing = usePlayerStore((s) => s.isPlaying);
  const isCurrent = current !== null && current.type === context.type && (current.id ?? null) === (context.id ?? null);
  const playLabel = isCurrent ? (playing ? "Pause" : "Resume") : "Play";
  const phone = usePhone();
  const [sheet, setSheet] = useState(false);
  const extra = (kit: MenuKit) => (typeof extraMenu === "function" ? extraMenu(kit) : extraMenu);
  const rows = (kit: MenuKit) => (
    <>
      <kit.Item disabled={cannotPlay} onSelect={() => playNextTracks(tracks, playSource(context))}>
        <ListStart aria-hidden /> Play next
      </kit.Item>
      <kit.Item disabled={cannotPlay} onSelect={() => addTracksToQueue(tracks, playSource(context))}>
        <ListEnd aria-hidden /> Add to queue
      </kit.Item>
      {addPayload && <AddToPlaylistSub kit={kit} payload={addPayload} label={label} disabled={tracks.length === 0} />}
      {extraMenu && <kit.Separator />}
      {extra(kit)}
      {moduleTarget && <StorageMenuItems kit={kit} target={{ type: moduleTarget.type, ids: [moduleTarget.id], label }} />}
      {moduleTarget && <ModuleActionItems kit={kit} targetType={moduleTarget.type} ids={[moduleTarget.id]} />}
      {moduleTarget && <FlowRunItems kit={kit} entityType={moduleTarget.type} entityId={moduleTarget.id} />}
    </>
  );

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button
        size="lg"
        className="h-11 gap-2 rounded-full px-5"
        disabled={cannotPlay && !isCurrent}
        onClick={() => {
          if (isCurrent) return playing ? usePlayerStore.getState().pause() : usePlayerStore.getState().play();
          return onPlay ? onPlay(false) : playTracks(tracks, 0, { context, shuffle: false, source: playSource(context) });
        }}
        aria-label={`${playLabel} ${label}`}
        data-testid="collection-play"
        data-state={isCurrent ? (playing ? "playing" : "paused") : undefined}
      >
        {isCurrent && playing ? <Pause className="size-4" fill="currentColor" aria-hidden /> : <Play className="size-4" fill="currentColor" aria-hidden />} {playLabel}
      </Button>
      <Button
        variant="outline"
        size="lg"
        className="h-11 gap-2 rounded-full px-4"
        disabled={cannotPlay}
        onClick={() => (onPlay ? onPlay(true) : playTracks(tracks, 0, { context, shuffle: true, source: playSource(context) }))}
        aria-label={`Shuffle ${label}`}
      >
        <Shuffle className="size-4" aria-hidden /> Shuffle
      </Button>
      {favorite && (
        <Button
          variant="ghost"
          size="icon-lg"
          className={cn("size-11 rounded-full", liked && "text-brand")}
          aria-pressed={liked}
          aria-label={liked ? `Remove ${label} from your library` : `Save ${label} to your library`}
          title={liked ? "Saved to your library" : "Save to your library"}
          disabled={favorites.isPending && ids.length > 0}
          onClick={() => toggleFavorite.mutate({ id: favorite.id, liked: !liked })}
        >
          <Heart className="size-5" fill={liked ? "currentColor" : "none"} aria-hidden />
        </Button>
      )}
      {extraButtons}
      {phone && (typeof extraMenu === "function" || !extraMenu) ? (
        <>
          <Button variant="ghost" size="icon-lg" className="size-11 rounded-full" aria-label={`More actions for ${label}`} aria-haspopup="dialog" onClick={() => setSheet(true)}>
            <MoreHorizontal className="size-5" aria-hidden />
          </Button>
          <MenuSheet open={sheet} onOpenChange={setSheet} title={label} testId="collection-sheet">
            {rows(sheetKit)}
          </MenuSheet>
        </>
      ) : (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-lg" className="size-11 rounded-full" aria-label={`More actions for ${label}`}>
              <MoreHorizontal className="size-5" aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-56">
            {rows(dropdownKit)}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  );
}
