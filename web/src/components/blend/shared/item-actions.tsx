"use client";

/**
 * Sonara Blend (Phase 42): Play, Shuffle and the "More" menu (play next, add to queue, add to playlist) of the library's
 * `CollectionActions` for a list of Blend tracks, in the Blend's playback context (`{ type: "blend", id }`, so plays
 * count for it), plus "Save as playlist" through the area's own route (`onSave`). Only playable tracks play, queue or
 * are added; the actions say in numbers how many are left out.
 */
import { ListPlus } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { CollectionActions } from "@/components/library/collection-actions";
import type { MenuKit } from "@/components/library/menu-kit";
import { SaveDialog, type SavedPlaylist } from "@/components/timemachine/shared/item-actions";
import { Button } from "@/components/ui/button";
import { blendContext, leftOutText, playableTracks, unplayableCount } from "@/lib/blend/items";
import type { BlendItem } from "@/lib/blend/types";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";

export type { SavedPlaylist };

export interface BlendItemActionsProps {
  items: readonly BlendItem[];
  /** The Blend whose tracks these are: the playback context. */
  blendId: string;
  /** The list's name in the buttons' accessible names ("Play Road trip", "Shuffle Road trip"). */
  label: string;
  /** Save through the area's own route (`POST /blends/{id}/snapshots/{s}/save-playlist`, `POST /blends/{id}/playlists`…).
   * Without it there is no "Save as playlist". Needs `playlists.create` too. */
  onSave?: (name: string) => Promise<SavedPlaylist>;
  /** The name the save dialog starts with (default `label`). */
  playlistName?: string;
  /** What the save dialog says about the tracks (default: how many, and how many you can't play are left out). */
  saveNote?: string;
  extraButtons?: ReactNode;
  extraMenu?: ReactNode | ((kit: MenuKit) => ReactNode);
  disabled?: boolean;
}

function tracksText(n: number): string {
  return n === 1 ? "1 track" : `${n.toLocaleString("en-US")} tracks`;
}

export function BlendItemActions({ items, blendId, label, onSave, playlistName, saveNote, extraButtons, extraMenu, disabled }: BlendItemActionsProps) {
  const tracks = useMemo(() => playableTracks(items), [items]);
  const ids = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const leftOut = useMemo(() => unplayableCount(items), [items]);
  const context = useMemo(() => blendContext(blendId), [blendId]);
  const canCreate = useCanCreatePlaylists();
  const [open, setOpen] = useState(false);
  const canSave = Boolean(onSave) && canCreate && items.length > 0;
  const note =
    saveNote ??
    `${tracksText(tracks.length)}, in this order.${leftOut > 0 ? ` ${leftOut === 1 ? "1 track you can’t play is" : `${leftOut.toLocaleString("en-US")} tracks you can’t play are`} left out.` : ""} It doesn’t change with the Blend.`;
  return (
    <div className="grid min-w-0 gap-2" data-testid="blend-item-actions">
      <CollectionActions
        tracks={tracks}
        context={context}
        label={label}
        addPayload={ids.length > 0 ? { track_ids: ids } : undefined}
        extraMenu={extraMenu}
        disabled={disabled || tracks.length === 0}
        extraButtons={
          <>
            {canSave && (
              <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" disabled={disabled} onClick={() => setOpen(true)} data-testid="blend-save-playlist">
                <ListPlus className="size-4" aria-hidden /> Save as playlist
              </Button>
            )}
            {extraButtons}
          </>
        }
      />
      {leftOut > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="blend-left-out">
          {leftOutText(leftOut, items.length)}
        </p>
      )}
      {open && onSave && (
        <SaveDialog open={open} onOpenChange={setOpen} initialName={playlistName ?? label} tracks={tracks.length} leftOut={leftOut} note={note} save={onSave} testIdPrefix="blend" />
      )}
    </div>
  );
}
