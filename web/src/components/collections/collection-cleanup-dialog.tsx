"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/states";
import type { UUID } from "@/lib/api/types";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { CLEANUP_REASONS, experienceApi, formatBytes, type CleanupPreview } from "@/lib/collections/experience";
import type { Collection, CollectionJob } from "@/lib/collections/types";

/** The preview job's result, while it's ready. */
function previewOf(job: CollectionJob | undefined): CleanupPreview | null {
  if (!job || job.state !== "ready") return null;
  return job.result as unknown as CleanupPreview;
}

/**
 * §51.49: preview which of a collection's recordings could leave the library, and move the chosen unreferenced ones to
 * the backup folder (restorable). Nothing happens without the preview and an explicit confirmation.
 */
export function CollectionCleanupDialog({ collection, open, onOpenChange }: { collection: Collection; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canRemove = hasPermission(user, "library.manage");
  const [jobId, setJobId] = useState<UUID | null>(null);
  const [chosen, setChosen] = useState<Set<UUID>>(new Set());
  const [confirmed, setConfirmed] = useState(false);
  const start = useMutation({
    mutationFn: () => experienceApi.cleanupPreview(collection.id),
    onSuccess: ({ job }) => setJobId(job.id),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the preview.")),
  });
  const job = useQuery({
    queryKey: ["collections", "cleanup", jobId],
    queryFn: () => collectionsApi.job(jobId as UUID),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.state) ? 1500 : false),
  });
  const preview = previewOf(job.data);
  const removable = preview?.items.filter((i) => i.removable) ?? [];
  const run = useMutation({
    mutationFn: () => experienceApi.cleanup(collection.id, jobId as UUID, [...chosen]),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      if (result.job) toast.success("The cleanup runs in the background.");
      else toast.success(`${result.moved} recording${result.moved === 1 ? "" : "s"} moved to the backup folder`, { description: result.skipped.length ? `${result.skipped.length} were skipped: something refers to them now.` : undefined });
      close(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t move the recordings.")),
  });
  const close = (next: boolean) => {
    if (run.isPending) return;
    if (!next) {
      setJobId(null);
      setChosen(new Set());
      setConfirmed(false);
    }
    onOpenChange(next);
  };
  const toggle = (id: UUID, on: boolean) =>
    setChosen((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const chosenBytes = removable.filter((i) => chosen.has(i.track_id)).reduce((sum, i) => sum + i.size_bytes, 0);
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="collection-cleanup">
        <DialogHeader>
          <DialogTitle>Clean up “{collection.name}”’s music</DialogTitle>
          <DialogDescription>
            Deleting or archiving a collection never removes music. This is a separate step: see which of its recordings nothing else uses, then move the ones you choose
            out of the library.
          </DialogDescription>
        </DialogHeader>
        {jobId === null ? (
          <div className="grid gap-3">
            <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
              <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
              <span>
                Recordings stay when another collection wants them, they’re in a playlist, someone liked them, a storage rule keeps them, they have a verified copy or a
                backup elsewhere, or their library is read-only. The preview changes nothing.
              </span>
            </p>
            <Button className="justify-self-start" onClick={() => start.mutate()} disabled={start.isPending} data-testid="cleanup-preview-start">
              {start.isPending ? "Starting…" : "Preview the cleanup"}
            </Button>
          </div>
        ) : job.isError ? (
          <ErrorState error={job.error} title="Couldn’t load the preview" onRetry={() => void job.refetch()} />
        ) : !job.data || ["queued", "running"].includes(job.data.state) ? (
          <p className="text-sm text-muted-foreground" aria-live="polite">
            Checking what refers to each recording…
          </p>
        ) : job.data.state !== "ready" || !preview ? (
          <p className="text-sm text-destructive" role="alert">
            {job.data.error ?? "The preview didn’t finish. Start it again."}
          </p>
        ) : (
          <div className="grid gap-3" data-testid="cleanup-preview">
            <p className="text-sm">
              {preview.removable.toLocaleString("en-US")} of {preview.total.toLocaleString("en-US")} recordings could leave the library ({formatBytes(preview.removable_bytes)}).{" "}
              {preview.protected.toLocaleString("en-US")} stay:
            </p>
            <ul className="grid gap-0.5 text-sm text-muted-foreground">
              {Object.entries(preview.counts)
                .filter(([, n]) => n > 0)
                .map(([reason, n]) => (
                  <li key={reason}>
                    {CLEANUP_REASONS[reason] ?? reason}: {n.toLocaleString("en-US")}
                  </li>
                ))}
            </ul>
            {removable.length > 0 && (
              <fieldset className="grid gap-1">
                <legend className="mb-1 text-sm font-medium">Recordings nothing else uses</legend>
                <div className="flex gap-2 pb-1">
                  <Button type="button" variant="outline" size="sm" onClick={() => setChosen(new Set(removable.map((i) => i.track_id)))}>
                    Choose all
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={() => setChosen(new Set())} disabled={chosen.size === 0}>
                    Choose none
                  </Button>
                </div>
                <ul className="grid max-h-64 gap-0.5 overflow-y-auto rounded-xl border p-1">
                  {removable.map((item) => (
                    <li key={item.track_id} className="flex min-h-11 items-center gap-2 px-2">
                      <Checkbox id={`cleanup-${item.track_id}`} checked={chosen.has(item.track_id)} onCheckedChange={(v) => toggle(item.track_id, v === true)} />
                      <label htmlFor={`cleanup-${item.track_id}`} className="min-w-0 flex-1 truncate text-sm">
                        {item.title}
                        {item.artist ? <span className="text-muted-foreground"> · {item.artist}</span> : null}
                      </label>
                      <span className="text-xs tabular-nums text-muted-foreground">{formatBytes(item.size_bytes)}</span>
                    </li>
                  ))}
                </ul>
              </fieldset>
            )}
            {!canRemove ? (
              <p className="text-sm text-muted-foreground">Moving recordings out of the library needs the “Manage the library” permission (library.manage).</p>
            ) : (
              removable.length > 0 && (
                <div className="flex items-start gap-2">
                  <Checkbox id="cleanup-confirm" checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} />
                  <label htmlFor="cleanup-confirm" className="text-sm text-pretty">
                    Move {chosen.size.toLocaleString("en-US")} recording{chosen.size === 1 ? "" : "s"} ({formatBytes(chosenBytes)}) to the backup folder. They leave the library
                    after its next scan and can be put back from{" "}
                    <Link href="/library/duplicates" className="underline underline-offset-4">
                      Duplicate review → Backed-up files
                    </Link>
                    .
                  </label>
                </div>
              )
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => close(false)} disabled={run.isPending}>
            Close
          </Button>
          {preview && canRemove && removable.length > 0 && (
            <Button variant="destructive" onClick={() => run.mutate()} disabled={!confirmed || chosen.size === 0 || run.isPending} data-testid="cleanup-confirm">
              {run.isPending ? "Moving…" : "Move to the backup folder"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
