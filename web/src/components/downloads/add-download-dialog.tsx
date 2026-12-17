"use client";

import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { IMPORTER_OFF, useCompilationOptions } from "@/components/compilations/use-compilation-options";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { splitApi, type SplitDownload } from "@/lib/compilations/split";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";

const NO_PLAYLIST = "none";

/** `playlistId`: opened from a playlist, which is chosen already (one of your own manual playlists). */
export function AddDownloadDialog({ open, onOpenChange, playlistId }: { open: boolean; onOpenChange: (open: boolean) => void; playlistId?: string }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-md">
        {open && <AddDownloadForm onDone={() => onOpenChange(false)} initialPlaylistId={playlistId} />}
      </DialogContent>
    </Dialog>
  );
}

function AddDownloadForm({ onDone, initialPlaylistId }: { onDone: () => void; initialPlaylistId?: string }) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const playlists = usePlaylistsIndex();
  // Smart and synced playlists, and one a Blend keeps, get their tracks from elsewhere: a download can't be added to them.
  const own = (playlists.data?.playlists ?? []).filter((p) => p.is_owner && p.kind !== "source_managed" && p.kind !== "smart" && p.kind !== "blend");
  const canSplit = hasPermission(user, "imports.create");
  const importer = useCompilationOptions().data;
  const importerOff = importer?.enabled === false;
  const [url, setUrl] = useState("");
  const [playlistId, setPlaylistId] = useState(initialPlaylistId ?? NO_PLAYLIST);
  const [split, setSplit] = useState(false);
  const [replace, setReplace] = useState(true);
  const [sameArtist, setSameArtist] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notAuthorized, setNotAuthorized] = useState<string | null>(null);
  const splitting = canSplit && !importerOff && split;

  const add = useMutation({
    mutationFn: () =>
      splitApi.download({
        url: url.trim(),
        playlist_id: playlistId === NO_PLAYLIST ? null : playlistId,
        split: splitting ? { replace_in_playlist: replace, same_artist: sameArtist } : null,
      }),
    onSuccess: (job: SplitDownload) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      const then = job.split?.state === "waiting" ? " It’s split into tracks once it’s in your library." : "";
      if (job.state === "skipped") toast.info(`${job.message ?? "Already in your library."}${then}`);
      else if (job.state === "awaiting_approval") toast.success(`Requested. It starts once an administrator approves it.${then}`);
      else toast.success(`Download queued.${then}`);
      if (job.split && job.split.state === "skipped" && job.split.message) toast.info(job.split.message);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && error.details?.reason === "not_authorized") {
        setNotAuthorized(error.message);
        setErrors({});
        return;
      }
      setNotAuthorized(null);
      if (isApiError(error) && Object.keys(error.fields).length) {
        const fields = error.fieldErrors;
        // A missing managed library is a server setup problem, not a URL problem.
        setErrors(fields.destination_root_id ? { form: `Downloads aren’t set up yet: ${fields.destination_root_id}.` } : fields);
      } else setErrors({ form: errorMessage(error, "Couldn’t add the download.") });
    },
  });

  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        setNotAuthorized(null);
        if (!/^https?:\/\//i.test(url.trim())) return setErrors({ url: "Paste a link to a single YouTube or YouTube Music video." });
        setErrors({});
        add.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Add a download</DialogTitle>
        <DialogDescription>
          Single videos only; for a whole playlist or channel use a YouTube import, which matches against your library first.
        </DialogDescription>
      </DialogHeader>
      <FormAlert>{errors.form}</FormAlert>
      {notAuthorized && (
        <div role="alert" className="flex items-start gap-2.5 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="not-authorized">
          <ShieldAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="grid gap-1">
            <p className="font-medium">This source isn’t authorized</p>
            <p className="text-muted-foreground">
              Sonara only downloads from videos, playlists or channels an administrator has approved.{" "}
              {hasPermission(user, "acquisition.manage") ? (
                <Link href="/settings/acquisition" className="font-medium text-foreground underline-offset-4 hover:underline" onClick={onDone}>
                  Authorize it in Settings → Acquisition
                </Link>
              ) : (
                "Ask an administrator to authorize it."
              )}
            </p>
          </div>
        </div>
      )}
      <FormField label="Video link" error={errors.url}>
        {(control) => (
          <Input {...control} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.youtube.com/watch?v=…" inputMode="url" autoFocus />
        )}
      </FormField>
      <FormField label="Add to playlist" optional hint="The track is added once it’s in your library.">
        {(control) => (
          <SelectField
            {...control}
            value={playlistId}
            onValueChange={setPlaylistId}
            options={[{ value: NO_PLAYLIST, label: "Don’t add to a playlist" }, ...own.map((p) => ({ value: p.id, label: p.name }))]}
          />
        )}
      </FormField>
      {canSplit && (
        <div className="grid rounded-xl border px-3" data-testid="download-split">
          <SwitchRow
            title="It’s a whole album or mix: split it into tracks"
            description={
              importerOff
                ? IMPORTER_OFF
                : "Once it’s downloaded, Sonara reads its chapters: the video’s chapters, chapters in the file or timestamps in its description. Clear chapters become tracks right away; anything else waits for you to check it, and you get a notification."
            }
            disabled={importerOff}
            control={(p) => <Switch {...p} checked={splitting} disabled={importerOff} onCheckedChange={setSplit} />}
          />
          {splitting && (
            <div className="grid border-t" data-testid="download-split-options">
              {playlistId !== NO_PLAYLIST && (
                <SwitchRow
                  title="The tracks take its place in the playlist"
                  description="In order, where the recording was. Off: the playlist keeps the recording and the tracks get a playlist of their own."
                  control={(p) => <Switch {...p} checked={replace} onCheckedChange={setReplace} />}
                />
              )}
              <SwitchRow
                title="Every song is by the same artist"
                description="An album by one artist. Leave it off for a mix: songs whose artist isn’t named are identified later."
                control={(p) => <Switch {...p} checked={sameArtist} onCheckedChange={setSameArtist} />}
              />
            </div>
          )}
        </div>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={add.isPending}>
          {add.isPending ? "Adding…" : "Add download"}
        </Button>
      </DialogFooter>
    </form>
  );
}
