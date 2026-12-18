"use client";

import { ListEnd, ListMusic, ListStart, PencilLine } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import type { ApiTrack } from "@/lib/api/types";
import { addTracksToQueue, playNextTracks } from "@/lib/library/play";
import { rangeBetween } from "@/lib/library/reorder";
import { isPlayable } from "@/lib/library/track-mapping";
import { MAX_BULK_TRACKS } from "@/lib/metadata/edit";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { dropdownKit } from "./menu-kit";
import { usePlaySource } from "./play-source-scope";
import { AddToPlaylistItems } from "./track-menu";
import { StorageSelectionMenu } from "@/components/storage/storage-menu";

/** Checkbox selection over an ordered list of ids; shift-click selects a range. */
export function useTrackSelection(order: string[]) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  // Forget selections for rows that disappeared (reloads, filters).
  const visible = useMemo(() => {
    const present = new Set(order);
    return new Set([...selected].filter((id) => present.has(id)));
  }, [selected, order]);

  const toggle = useCallback(
    (id: string, shift: boolean) => {
      setSelected((current) => {
        const next = new Set(current);
        if (shift && anchor) for (const rid of rangeBetween(order, anchor, id)) next.add(rid);
        else if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      if (!shift) setAnchor(id);
    },
    [anchor, order],
  );
  const clear = useCallback(() => {
    setSelected(new Set());
    setAnchor(null);
  }, []);
  const selectAll = useCallback(() => setSelected(new Set(order)), [order]);
  const ids = order.filter((id) => visible.has(id));
  return { selected: visible, ids, toggle, clear, selectAll, isSelected: (id: string) => visible.has(id) };
}

export type TrackSelection = ReturnType<typeof useTrackSelection>;

/** Row checkbox, visible on hover/focus on larger screens and always on touch. */
export function SelectCheckbox({ selection, id, label }: { selection: TrackSelection; id: string; label: string }) {
  return (
    <Checkbox
      checked={selection.isSelected(id)}
      aria-label={`Select ${label}`}
      onClick={(e) => {
        e.stopPropagation();
        selection.toggle(id, e.shiftKey);
      }}
      onKeyDown={(e) => e.stopPropagation()}
      onCheckedChange={() => undefined}
      className="opacity-100 md:opacity-0 md:group-hover:opacity-100 md:group-focus-visible:opacity-100 md:group-has-[:focus-visible]:opacity-100 md:pointer-coarse:opacity-100 data-[state=checked]:opacity-100"
    />
  );
}

/** Sticky toolbar for the selected tracks: queue, playlist and (for editors) "Edit N tracks…". */
export function SelectionToolbar({ selection, tracks, total }: { selection: TrackSelection; tracks: ApiTrack[]; total: number }) {
  const canEdit = useCanEditMetadata();
  const openMetadata = useMetadataDialogStore((s) => s.open);
  const playSource = usePlaySource();
  if (selection.ids.length === 0) return null;
  const byId = new Map(tracks.map((t) => [t.id, t]));
  const chosen = selection.ids.map((id) => byId.get(id)).filter((t): t is ApiTrack => Boolean(t));
  const playable = chosen.filter(isPlayable);
  const count = selection.ids.length;
  return (
    <div
      role="toolbar"
      aria-label="Selected tracks"
      className="sticky top-2 z-10 flex flex-wrap items-center gap-1.5 rounded-xl border bg-popover/95 px-3 py-2 shadow-sm backdrop-blur"
      data-testid="selection-toolbar"
    >
      <span className="mr-1 text-sm font-medium" aria-live="polite">
        {count.toLocaleString()} selected
      </span>
      {canEdit && (
        <Button
          size="sm"
          variant="default"
          disabled={count > MAX_BULK_TRACKS}
          title={count > MAX_BULK_TRACKS ? `Up to ${MAX_BULK_TRACKS.toLocaleString()} tracks at once` : undefined}
          onClick={() => openMetadata({ kind: "bulk-edit", trackIds: selection.ids, onDone: selection.clear })}
        >
          <PencilLine aria-hidden /> Edit {count.toLocaleString()} track{count === 1 ? "" : "s"}…
        </Button>
      )}
      <Button size="sm" variant="ghost" disabled={playable.length === 0} onClick={() => playNextTracks(playable, playSource())}>
        <ListStart aria-hidden /> Play next
      </Button>
      <Button size="sm" variant="ghost" disabled={playable.length === 0} onClick={() => addTracksToQueue(playable, playSource())}>
        <ListEnd aria-hidden /> Add to queue
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant="ghost">
            <ListMusic aria-hidden /> Add to playlist
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="max-h-80 w-60 overflow-y-auto">
          <AddToPlaylistItems kit={dropdownKit} payload={{ track_ids: selection.ids }} label={`${count} tracks`} />
        </DropdownMenuContent>
      </DropdownMenu>
      <StorageSelectionMenu trackIds={selection.ids} />
      <div className="ml-auto flex gap-1">
        {count < total && (
          <Button size="sm" variant="ghost" onClick={selection.selectAll}>
            Select all{total > 0 ? ` ${total.toLocaleString()}` : ""}
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={selection.clear}>
          Clear
        </Button>
      </div>
    </div>
  );
}
