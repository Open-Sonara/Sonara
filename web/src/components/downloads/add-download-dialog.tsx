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
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { downloadsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";

const NO_PLAYLIST = "none";

export function AddDownloadDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">{open && <AddDownloadForm onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function AddDownloadForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const playlists = usePlaylistsIndex();
  const own = (playlists.data?.playlists ?? []).filter((p) => p.is_owner && p.kind !== "source_managed");
  const [url, setUrl] = useState("");
  const [playlistId, setPlaylistId] = useState(NO_PLAYLIST);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notAuthorized, setNotAuthorized] = useState<string | null>(null);

  const add = useMutation({
    mutationFn: () => downloadsApi.create({ url: url.trim(), playlist_id: playlistId === NO_PLAYLIST ? null : playlistId }),
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      if (job.state === "skipped") toast.info(job.message ?? "Already in your library.");
      else if (job.state === "awaiting_approval") toast.success("Requested. It starts once an administrator approves it.");
      else toast.success("Download queued");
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
