"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ListMusic, Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { foldersApi, playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { Playlist, PlaylistVisibility } from "@/lib/api/types";
import { invalidatePlaylist, useAddToPlaylist, useCanCreatePlaylists, usePlaylistsIndex, type AddPayload } from "@/lib/library/use-playlists";
import { useDialogStore, type PlaylistSeed } from "@/stores/dialog-store";

const NAME_MAX = 120;

export function VisibilityField({ value, onChange }: { value: PlaylistVisibility; onChange: (v: PlaylistVisibility) => void }) {
  const options: { value: PlaylistVisibility; title: string; description: string; disabled?: boolean }[] = [
    { value: "private", title: "Private", description: "Only you can see it." },
    { value: "authenticated", title: "All users", description: "Everyone signed in to this server can view and duplicate it." },
    { value: "shared", title: "Selected users", description: "Sharing with specific people arrives in Phase 9.", disabled: true },
  ];
  return (
    <fieldset className="grid gap-2">
      <legend className="pb-1 text-sm font-medium">Visibility</legend>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as PlaylistVisibility)} className="grid gap-2" aria-label="Visibility">
        {options.map((o) => (
          <Label
            key={o.value}
            htmlFor={`vis-${o.value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60"
          >
            <RadioGroupItem id={`vis-${o.value}`} value={o.value} disabled={o.disabled} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{o.title}</span>
              <span className="text-xs text-muted-foreground">{o.description}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

function CreatePlaylistForm({ folderId, seed, onDone }: { folderId: string | null; seed: PlaylistSeed | null; onDone: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  // Named after an album/artist when created from one; otherwise the user names it.
  const [name, setName] = useState((seed?.albumId || seed?.artistId) && seed.label ? seed.label.slice(0, NAME_MAX) : "");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: async () => {
      const playlist = await playlistsApi.create({
        name: name.trim(),
        description: description.trim() || undefined,
        folder_id: folderId,
        track_ids: seed?.trackIds,
      });
      if (seed?.albumId || seed?.artistId) {
        const result = await playlistsApi.addTracks(playlist.id, { album_id: seed.albumId, artist_id: seed.artistId });
        return result.playlist;
      }
      return playlist;
    },
    onSuccess: (playlist) => {
      invalidatePlaylist(queryClient, playlist.id);
      toast.success(`Created “${playlist.name}”`);
      onDone();
      router.push(`/playlists/${playlist.id}`);
    },
    onError: (err) => setError(isApiError(err) ? (err.fieldErrors.name ?? err.message) : errorMessage(err)),
  });

  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (!name.trim()) return setError("Give the playlist a name.");
        if (name.trim().length > NAME_MAX) return setError(`Use at most ${NAME_MAX} characters.`);
        setError(null);
        create.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>New playlist</DialogTitle>
        <DialogDescription>
          {seed?.trackIds?.length
            ? `It will start with ${seed.trackIds.length === 1 ? "this track" : `${seed.trackIds.length} tracks`}.`
            : seed?.albumId
              ? "It will start with this album."
              : seed?.artistId
                ? "It will start with this artist’s tracks."
                : "Add tracks from any album, artist or search result."}
        </DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={error}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} autoFocus maxLength={NAME_MAX + 20} />}
      </FormField>
      <FormField label="Description" optional>
        {(control) => <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} className="min-h-20" />}
      </FormField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Creating…" : "Create playlist"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function FolderNameForm({ mode, id, parentId, initial, onDone }: { mode: "create" | "rename"; id?: string; parentId?: string | null; initial: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => (mode === "create" ? foldersApi.create({ name: name.trim(), parent_id: parentId ?? null }) : foldersApi.rename(id!, name.trim())),
    onSuccess: () => {
      invalidatePlaylist(queryClient);
      toast.success(mode === "create" ? `Created folder “${name.trim()}”` : "Folder renamed");
      onDone();
    },
    onError: (err) => setError(isApiError(err) ? (err.fieldErrors.name ?? err.fieldErrors.parent_id ?? err.message) : errorMessage(err)),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!name.trim()) return setError("Give the folder a name.");
        setError(null);
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>{mode === "create" ? "New folder" : "Rename folder"}</DialogTitle>
        <DialogDescription>Folders group playlists in the sidebar. They can be nested up to four levels.</DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={error}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} autoFocus />}
      </FormField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : mode === "create" ? "Create folder" : "Rename"}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Edit name, description and visibility of a playlist you own. */
export function EditPlaylistDialog({ playlist, open, onOpenChange }: { playlist: Playlist; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">{open && <EditPlaylistForm playlist={playlist} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function EditPlaylistForm({ playlist, onDone }: { playlist: Playlist; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(playlist.name);
  const [description, setDescription] = useState(playlist.description);
  const [visibility, setVisibility] = useState<PlaylistVisibility>(playlist.visibility);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () =>
      playlistsApi.update(playlist.id, { name: name.trim(), description: description.trim(), visibility, expected_version: playlist.version }),
    onSuccess: (saved) => {
      invalidatePlaylist(queryClient, saved.id);
      toast.success("Playlist updated");
      onDone();
    },
    onError: (err) => {
      if (isApiError(err) && err.status === 409) {
        invalidatePlaylist(queryClient, playlist.id);
        toast.error("This playlist changed elsewhere. The latest version has been loaded; please try again.");
        onDone();
        return;
      }
      if (isApiError(err) && Object.keys(err.fields).length) setErrors(err.fieldErrors);
      else toast.error(errorMessage(err, "Couldn’t save the playlist."));
    },
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!name.trim()) return setErrors({ name: "Give the playlist a name." });
        setErrors({});
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Edit details</DialogTitle>
        <DialogDescription>Change how this playlist is named, described and shared.</DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <FormField label="Description" optional error={errors.description}>
        {(control) => <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} className="min-h-20" />}
      </FormField>
      <VisibilityField value={visibility} onChange={setVisibility} />
      {errors.visibility && <p role="alert" className="text-[0.8rem] text-destructive">{errors.visibility}</p>}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** "Add to playlist" as a dialog for narrow screens. */
function AddToPlaylistDialog({ payload, label, onDone }: { payload: AddPayload; label?: string; onDone: () => void }) {
  const playlists = usePlaylistsIndex();
  const add = useAddToPlaylist();
  const canCreate = useCanCreatePlaylists();
  const open = useDialogStore((s) => s.open);
  const own = (playlists.data?.playlists ?? []).filter((p) => p.is_owner && p.kind !== "source_managed" && p.kind !== "smart" && p.id !== payload.playlist_id);
  return (
    <Dialog open onOpenChange={(o) => !o && onDone()}>
      <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-sm" data-testid="add-to-playlist-dialog">
        <DialogHeader>
          <DialogTitle>Add to playlist</DialogTitle>
          {label && <DialogDescription className="truncate">{label}</DialogDescription>}
        </DialogHeader>
        <ul className="grid gap-1" aria-label="Your playlists">
          {canCreate && (
            <li>
              <button
                type="button"
                onClick={() => open({ kind: "create-playlist", folderId: null, seed: { trackIds: payload.track_ids, albumId: payload.album_id, artistId: payload.artist_id, label } })}
                className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm font-medium outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
              >
                <Plus className="size-4" aria-hidden /> New playlist…
              </button>
            </li>
          )}
          {playlists.isPending ? (
            <li className="px-3 py-2 text-sm text-muted-foreground">Loading playlists…</li>
          ) : own.length === 0 ? (
            <li className="px-3 py-2 text-sm text-muted-foreground">No playlists yet</li>
          ) : (
            own.map((playlist) => (
              <li key={playlist.id}>
                <button
                  type="button"
                  onClick={() => {
                    void add(playlist, payload);
                    onDone();
                  }}
                  className="flex w-full min-w-0 items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <ListMusic className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="truncate">{playlist.name}</span>
                </button>
              </li>
            ))
          )}
        </ul>
      </DialogContent>
    </Dialog>
  );
}

/** Hosts the playlist/folder dialogs opened from menus anywhere in the app. */
export function PlaylistDialogs() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const dialog = useDialogStore((s) => s.dialog);
  const close = useDialogStore((s) => s.close);
  const formOpen = dialog?.kind === "create-playlist" || dialog?.kind === "create-folder" || dialog?.kind === "rename-folder";

  return (
    <>
      {dialog?.kind === "add-to-playlist" && <AddToPlaylistDialog payload={dialog.payload} label={dialog.label} onDone={close} />}
      {dialog?.kind === "edit-playlist" && (
        <EditPlaylistDialog playlist={dialog.playlist} open onOpenChange={(open) => !open && close()} />
      )}
      <Dialog open={formOpen} onOpenChange={(open) => !open && close()}>
        <DialogContent className="sm:max-w-md">
          {dialog?.kind === "create-playlist" && <CreatePlaylistForm folderId={dialog.folderId} seed={dialog.seed} onDone={close} />}
          {dialog?.kind === "create-folder" && <FolderNameForm mode="create" parentId={dialog.parentId} initial="" onDone={close} />}
          {dialog?.kind === "rename-folder" && <FolderNameForm mode="rename" id={dialog.id} initial={dialog.name} onDone={close} />}
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={dialog?.kind === "delete-folder"}
        onOpenChange={(open) => !open && close()}
        title={`Delete folder “${dialog?.kind === "delete-folder" ? dialog.name : ""}”?`}
        description="Sub-folders are removed too. The playlists inside move to the top level; none are deleted."
        confirmLabel="Delete folder"
        destructive
        onConfirm={async () => {
          if (dialog?.kind !== "delete-folder") return;
          try {
            await foldersApi.remove(dialog.id);
            invalidatePlaylist(queryClient);
            toast.success("Folder deleted");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the folder."));
            throw error;
          }
        }}
      />
      <ConfirmDialog
        open={dialog?.kind === "delete-playlist"}
        onOpenChange={(open) => !open && close()}
        title={`Delete “${dialog?.kind === "delete-playlist" ? dialog.name : ""}”?`}
        description="The playlist is removed for everyone who can see it. Your music files are not affected."
        confirmLabel="Delete playlist"
        destructive
        onConfirm={async () => {
          if (dialog?.kind !== "delete-playlist") return;
          try {
            await playlistsApi.remove(dialog.id);
            invalidatePlaylist(queryClient);
            queryClient.removeQueries({ queryKey: ["playlists", "detail", dialog.id] });
            toast.success("Playlist deleted");
            if (dialog.navigateAway || window.location.pathname === `/playlists/${dialog.id}`) router.push("/library?tab=playlists");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the playlist."));
            throw error;
          }
        }}
      />
    </>
  );
}
