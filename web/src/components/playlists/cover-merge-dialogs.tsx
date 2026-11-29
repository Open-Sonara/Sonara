"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ImageUp, RotateCcw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Playlist } from "@/lib/api/types";
import { invalidatePlaylist, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { DemoReason } from "@/components/demo/demo-reason";
import { canDeleteMergedSources, MAX_MERGE_SOURCES } from "@/lib/playlists/sharing";
import { PlaylistCover } from "./playlist-grid";

const ACCEPT = "image/jpeg,image/png,image/webp,image/gif";

function apiProblem(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const first = Object.values(error.fields).flat()[0];
    if (first) return first.charAt(0).toUpperCase() + first.slice(1) + (/[.!?]$/.test(first) ? "" : ".");
  }
  return errorMessage(error, fallback);
}

function CoverBody({ playlist, onDone }: { playlist: Playlist; onDone: () => void }) {
  const queryClient = useQueryClient();
  const demo = useDemoRestriction("uploads");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const preview = useMemo(() => (file ? URL.createObjectURL(file) : null), [file]);
  useEffect(() => () => (preview ? URL.revokeObjectURL(preview) : undefined), [preview]);
  const applied = (saved: Playlist) => {
    queryClient.setQueryData(queryKeys.playlist(playlist.id), saved);
    invalidatePlaylist(queryClient, playlist.id);
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
  };
  const upload = useMutation({
    mutationFn: (f: File) => playlistsApi.setCover(playlist.id, f),
    onSuccess: (saved) => {
      applied(saved);
      toast.success("Cover changed");
      onDone();
    },
    onError: (e) => setError(apiProblem(e, "Couldn’t use that image.")),
  });
  const reset = useMutation({
    mutationFn: () => playlistsApi.resetCover(playlist.id),
    onSuccess: (saved) => {
      applied(saved);
      toast.success("Using the generated cover");
      onDone();
    },
    onError: (e) => setError(apiProblem(e, "Couldn’t reset the cover.")),
  });
  return (
    <>
      <DialogHeader>
        <DialogTitle>Change cover</DialogTitle>
        <DialogDescription>JPEG, PNG, WebP or GIF. Without a custom cover, a mosaic of album artwork is used.</DialogDescription>
      </DialogHeader>
      <FormAlert>{error}</FormAlert>
      <div className="flex flex-wrap items-center gap-4">
        {preview ? (
          // eslint-disable-next-line @next/next/no-img-element -- a local preview (blob: URL) before upload
          <img src={preview} alt="Preview of the new cover" className="size-32 rounded-lg object-cover" data-testid="cover-preview" />
        ) : (
          <PlaylistCover playlist={playlist} className="size-32" />
        )}
        <div className="grid gap-2">
          <Label htmlFor="cover-file" className="text-sm font-medium">
            Choose an image
          </Label>
          <input
            id="cover-file"
            type="file"
            accept={ACCEPT}
            className="max-w-full text-sm file:mr-3 file:rounded-md file:border file:bg-background file:px-3 file:py-1.5 file:text-sm disabled:opacity-50"
            onChange={(e) => {
              setError(null);
              setFile(e.target.files?.[0] ?? null);
            }}
            disabled={Boolean(demo)}
            aria-describedby={demo ? "cover-demo" : undefined}
            data-testid="cover-file"
          />
          {demo && <DemoReason id="cover-demo" />}
        </div>
      </div>
      <DialogFooter className="flex-wrap gap-2">
        {playlist.artwork_url && (
          <Button type="button" variant="ghost" onClick={() => reset.mutate()} disabled={reset.isPending || upload.isPending} className="sm:mr-auto">
            <RotateCcw aria-hidden /> Use generated cover
          </Button>
        )}
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="button" onClick={() => file && upload.mutate(file)} disabled={!file || upload.isPending || Boolean(demo)} data-testid="cover-upload">
          <ImageUp aria-hidden /> {upload.isPending ? "Uploading…" : "Use this image"}
        </Button>
      </DialogFooter>
    </>
  );
}

export function CoverDialog({ playlist, open, onOpenChange }: { playlist: Playlist; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" data-testid="cover-dialog">
        {open && <CoverBody playlist={playlist} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function MergeBody({ playlist, onDone }: { playlist: Playlist; onDone: () => void }) {
  const queryClient = useQueryClient();
  const index = usePlaylistsIndex();
  const [picked, setPicked] = useState<string[]>([]);
  const [skip, setSkip] = useState(true);
  const [remove, setRemove] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const others = (index.data?.playlists ?? []).filter((p) => p.id !== playlist.id);
  const chosen = others.filter((p) => picked.includes(p.id));
  const deletable = canDeleteMergedSources(chosen);
  const merge = useMutation({
    mutationFn: () => playlistsApi.merge(playlist.id, { playlist_ids: picked, skip_duplicates: skip, delete_sources: deletable && remove, expected_version: playlist.version }),
    onSuccess: (r) => {
      queryClient.setQueryData(queryKeys.playlist(playlist.id), r.playlist);
      invalidatePlaylist(queryClient, playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
      for (const id of r.deleted) queryClient.removeQueries({ queryKey: queryKeys.playlist(id) });
      const parts = [`Added ${r.added} track${r.added === 1 ? "" : "s"}`];
      if (r.skipped_duplicates) parts.push(`${r.skipped_duplicates} already there were skipped`);
      if (r.deleted.length) parts.push(`${r.deleted.length} playlist${r.deleted.length === 1 ? "" : "s"} deleted`);
      toast.success(parts.join(" · "));
      onDone();
    },
    onError: (e) => {
      if (isApiError(e) && e.status === 409) {
        invalidatePlaylist(queryClient, playlist.id);
        setError("Someone else changed this playlist. The latest version is loaded; try again.");
        return;
      }
      setError(apiProblem(e, "Couldn’t merge the playlists."));
    },
  });
  const toggle = (id: string, on: boolean) => setPicked((ids) => (on ? (ids.length >= MAX_MERGE_SOURCES ? ids : [...ids, id]) : ids.filter((x) => x !== id)));
  return (
    <>
      <DialogHeader>
        <DialogTitle>Merge into “{playlist.name}”</DialogTitle>
        <DialogDescription>The tracks of the playlists you pick are added to the end, in order.</DialogDescription>
      </DialogHeader>
      <FormAlert>{error}</FormAlert>
      <fieldset className="grid gap-2">
        <legend className="pb-1 text-sm font-medium">Playlists to merge ({picked.length} of up to {MAX_MERGE_SOURCES})</legend>
        {others.length === 0 ? (
          <p className="text-sm text-muted-foreground">There are no other playlists to merge.</p>
        ) : (
          <ul className="scrollbar-thin grid max-h-64 gap-1 overflow-y-auto rounded-lg border p-1" aria-label="Playlists">
            {others.map((p) => (
              <li key={p.id}>
                <Label className="flex min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-sm font-normal hover:bg-accent">
                  <Checkbox checked={picked.includes(p.id)} onCheckedChange={(v) => toggle(p.id, v === true)} disabled={!picked.includes(p.id) && picked.length >= MAX_MERGE_SOURCES} />
                  <span className="min-w-0 flex-1 truncate">{p.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {p.is_owner ? "" : `${p.owner.display_name || p.owner.username} · `}
                    {p.entry_count}
                  </span>
                </Label>
              </li>
            ))}
          </ul>
        )}
      </fieldset>
      <div className="grid gap-3">
        <Label className="flex items-center justify-between gap-3 text-sm font-normal">
          Skip songs already in the playlist
          <Switch checked={skip} onCheckedChange={setSkip} />
        </Label>
        {deletable ? (
          <Label className="flex items-center justify-between gap-3 text-sm font-normal">
            Delete the merged playlists afterwards
            <Switch checked={remove} onCheckedChange={setRemove} data-testid="merge-delete" />
          </Label>
        ) : (
          picked.length > 0 && <p className="text-xs text-muted-foreground">The merged playlists can only be deleted when you own all of them and none is synchronized from a subscription.</p>
        )}
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button
          type="button"
          disabled={picked.length === 0 || merge.isPending}
          onClick={() => (deletable && remove ? setConfirming(true) : merge.mutate())}
          data-testid="merge-submit"
        >
          {merge.isPending ? "Merging…" : "Merge"}
        </Button>
      </DialogFooter>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Merge and delete ${picked.length} playlist${picked.length === 1 ? "" : "s"}?`}
        description={`After their tracks are added to “${playlist.name}”, ${chosen.map((p) => `“${p.name}”`).join(", ")} ${chosen.length === 1 ? "is" : "are"} deleted for everyone who can see ${chosen.length === 1 ? "it" : "them"}.`}
        confirmLabel="Merge and delete"
        destructive
        onConfirm={() => merge.mutateAsync().then(() => undefined)}
      />
    </>
  );
}

export function MergeDialog({ playlist, open, onOpenChange }: { playlist: Playlist; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md" data-testid="merge-dialog">
        {open && <MergeBody playlist={playlist} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}
