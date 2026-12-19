"use client";

/**
 * Sonara Time Machine (Phase 41): Play, Shuffle and the "More" menu (play next, add to queue, add to playlist) of the
 * library's `CollectionActions` for a list of items, plus "Save as playlist". Only playable items play, queue or are
 * saved (order and repeats kept); references are left out and the actions say how many. Saving makes a new private
 * playlist through `POST /playlists` (`playlists.create`), or through the area's own route when it passes `onSave`
 * (e.g. `POST /timemachine/mixes/{id}/save`, which keeps empty slots and reports what it skipped). Playback runs in
 * the client-only context `{ type: "timemachine", id: contextId }`.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ListPlus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { CollectionActions } from "@/components/library/collection-actions";
import type { MenuKit } from "@/components/library/menu-kit";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { Input } from "@/components/ui/input";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { invalidatePlaylist, useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { leftOutText, playableTracks, referenceCount, timeMachineContext, type TimeMachineItem } from "@/lib/timemachine/items";

export const PLAYLIST_NAME_MAX = 120;

/** What a save made: the new playlist, how many tracks it holds, how many recordings were left out. */
export interface SavedPlaylist {
  playlist_id: string;
  name: string;
  added: number;
  left_out: number;
}

export interface ItemActionsProps {
  items: TimeMachineItem[];
  /** The list's name, used in the buttons' accessible names ("Play Summer 2019"). */
  label: string;
  /** Playback context id, the same one the list's `ItemList` uses. */
  contextId: string;
  /** The name the save dialog starts with (default `label`). */
  playlistName?: string;
  /** Save through the area's own route instead of `POST /playlists` with the playable tracks. */
  onSave?: (name: string) => Promise<SavedPlaylist>;
  /** What the save dialog says about recordings that can't be played, with `onSave` (default: they're left out). */
  saveNote?: string;
  /** Offer "Save as playlist" (default true; also needs `playlists.create`). */
  save?: boolean;
  extraButtons?: ReactNode;
  extraMenu?: ReactNode | ((kit: MenuKit) => ReactNode);
  disabled?: boolean;
}

/** The "Save as playlist" dialog (also Blend's, `components/blend/shared/item-actions.tsx`). */
export function SaveDialog({
  open,
  onOpenChange,
  initialName,
  tracks,
  leftOut,
  note,
  save,
  testIdPrefix = "timemachine",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialName: string;
  tracks: number;
  leftOut: number;
  note?: string;
  save: (name: string) => Promise<SavedPlaylist>;
  testIdPrefix?: string;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const focus = useFocusReturn();
  const [name, setName] = useState(initialName.slice(0, PLAYLIST_NAME_MAX));
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: () => save(name.trim()),
    onSuccess: (saved) => {
      invalidatePlaylist(queryClient, saved.playlist_id);
      toast.success(`Saved “${saved.name}” with ${saved.added === 1 ? "1 track" : `${saved.added.toLocaleString("en-US")} tracks`}`, {
        description: leftOutText(saved.left_out) || undefined,
        action: { label: "Open", onClick: () => router.push(`/playlists/${saved.playlist_id}`) },
      });
      onOpenChange(false);
    },
    onError: (err) => setError(isApiError(err) ? (err.fieldErrors.name ?? err.message) : errorMessage(err, "Couldn’t save the playlist.")),
  });
  const description = note ?? `${tracks === 1 ? "1 track" : `${tracks.toLocaleString("en-US")} tracks`}, in this order.${leftOut > 0 ? ` ${leftOut === 1 ? "1 recording that can’t be played now is" : `${leftOut.toLocaleString("en-US")} recordings that can’t be played now are`} left out.` : ""}`;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" {...focus}>
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e: FormEvent) => {
            e.preventDefault();
            if (!name.trim()) return setError("Give the playlist a name.");
            if (name.trim().length > PLAYLIST_NAME_MAX) return setError(`Use at most ${PLAYLIST_NAME_MAX} characters.`);
            setError(null);
            mutation.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Save as playlist</DialogTitle>
            <DialogDescription data-testid={`${testIdPrefix}-save-description`}>{description}</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={error}>
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={PLAYLIST_NAME_MAX + 20} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending} data-testid={`${testIdPrefix}-save-submit`}>
              {mutation.isPending ? "Saving…" : "Save playlist"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function ItemActions({ items, label, contextId, playlistName, onSave, saveNote, save = true, extraButtons, extraMenu, disabled }: ItemActionsProps) {
  const tracks = useMemo(() => playableTracks(items), [items]);
  const ids = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const leftOut = useMemo(() => referenceCount(items), [items]);
  const context = useMemo(() => timeMachineContext(contextId), [contextId]);
  const canCreate = useCanCreatePlaylists();
  const [open, setOpen] = useState(false);
  const canSave = save && canCreate && (tracks.length > 0 || Boolean(onSave)) && items.length > 0;

  const saveTracks = async (name: string): Promise<SavedPlaylist> => {
    const playlist = await playlistsApi.create({ name, track_ids: ids });
    return { playlist_id: playlist.id, name: playlist.name, added: ids.length, left_out: leftOut };
  };

  return (
    <div className="grid min-w-0 gap-2" data-testid="timemachine-item-actions">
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
              <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" disabled={disabled} onClick={() => setOpen(true)} data-testid="timemachine-save-playlist">
                <ListPlus className="size-4" aria-hidden /> Save as playlist
              </Button>
            )}
            {extraButtons}
          </>
        }
      />
      {leftOut > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="timemachine-left-out">
          {leftOut === items.length
            ? "None of these recordings can be played now."
            : `${leftOut === 1 ? "1 recording can’t" : `${leftOut.toLocaleString("en-US")} recordings can’t`} be played now: ${leftOut === 1 ? "it stays" : "they stay"} in the list and ${leftOut === 1 ? "is" : "are"} left out of playback, the queue and playlists.`}
        </p>
      )}
      {open && <SaveDialog open={open} onOpenChange={setOpen} initialName={playlistName ?? label} tracks={tracks.length} leftOut={leftOut} note={onSave ? saveNote : undefined} save={onSave ?? saveTracks} />}
    </div>
  );
}
