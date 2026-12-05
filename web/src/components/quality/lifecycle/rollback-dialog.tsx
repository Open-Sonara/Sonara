"use client";

/**
 * Sonara Quality (Phase 36), QL: restoring a previous asset (§52.23). Shows what would change first (the rollback
 * preview: the file playing now and the one coming back, whether its backup can be reached), then starts the rollback
 * job. Nothing changes before the confirmation.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { qualityKeys } from "@/lib/quality/api";
import { formatOf, lifecycleApi, lifecycleKeys } from "@/lib/quality/lifecycle";
import type { QualityJob } from "@/lib/quality/types";

interface RollbackDialogProps {
  trackId: UUID;
  title?: string | null;
  backupId?: UUID;
  audioFileId?: UUID;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onStarted?: (job: QualityJob) => void;
}

export function RollbackDialog({ trackId, title, backupId, audioFileId, open, onOpenChange, onStarted }: RollbackDialogProps) {
  const queryClient = useQueryClient();
  const [retireCurrent, setRetireCurrent] = useState(false);
  const params = { ...(backupId ? { backup_id: backupId } : {}), ...(audioFileId ? { audio_file_id: audioFileId } : {}) };
  const preview = useQuery({
    queryKey: lifecycleKeys.rollbackPreview(trackId, params),
    queryFn: () => lifecycleApi.rollbackPreview(trackId, params),
    enabled: open,
    retry: false,
  });
  const start = useMutation({
    mutationFn: () => lifecycleApi.rollback(trackId, { ...params, retire_current: retireCurrent }),
    onSuccess: ({ job }) => {
      void queryClient.invalidateQueries({ queryKey: qualityKeys.track(trackId) });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.backups });
      toast.success("Restoring the previous file", { description: "It plays again once it’s back and checked." });
      onStarted?.(job);
      finish();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the restore.")),
  });
  // Closing by hand waits for a start in flight; a start that went through closes the dialog itself.
  const finish = () => {
    setRetireCurrent(false);
    onOpenChange(false);
  };
  const close = (next: boolean) => {
    if (start.isPending) return;
    if (!next) finish();
    else onOpenChange(next);
  };
  const data = preview.data;
  const blocked = !data ? null : data.already_preferred ? "This file is already the one that plays." : data.busy_job_id ? "An upgrade or restore of this recording is in progress: try again when it’s done." : !data.reachable ? "The backup’s storage location can’t be reached right now, so the file can’t come back yet. Try again when it’s reachable." : null;
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-lg" data-testid="rollback-dialog">
        <DialogHeader>
          <DialogTitle>Restore the previous file{title ? ` of “${title}”` : ""}?</DialogTitle>
          <DialogDescription>The recording keeps its playlists, likes, history and lyrics: only the file that plays changes.</DialogDescription>
        </DialogHeader>
        {preview.isPending ? (
          <p className="text-sm text-muted-foreground" aria-live="polite">
            Checking the previous file and its backup…
          </p>
        ) : preview.isError ? (
          <ErrorState error={preview.error} title="This file can’t be restored" />
        ) : data ? (
          <div className="grid gap-3" data-testid="rollback-preview">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="grid gap-0.5 rounded-lg border px-3 py-2">
                <span className="text-xs text-muted-foreground">Playing now</span>
                <span className="font-medium">{formatOf(data.before)}</span>
              </span>
              <ArrowRight className="size-4 text-muted-foreground" aria-label="becomes" />
              <span className="grid gap-0.5 rounded-lg border px-3 py-2">
                <span className="text-xs text-muted-foreground">After the restore</span>
                <span className="font-medium">{formatOf(data.after)}</span>
              </span>
            </div>
            {data.needs_restore && (
              <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
                <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span>The file is copied back from its backup and checked against the original file’s checksum before it plays.</span>
              </p>
            )}
            {blocked ? (
              <p className="text-sm text-destructive" role="alert">
                {blocked}
              </p>
            ) : (
              <div className="flex items-start gap-2">
                <Checkbox id="rollback-retire-current" checked={retireCurrent} onCheckedChange={(v) => setRetireCurrent(v === true)} />
                <label htmlFor="rollback-retire-current" className="text-sm text-pretty">
                  Also retire the file playing now (it’s backed up first). Otherwise it stays as another version.
                </label>
              </div>
            )}
          </div>
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={() => close(false)} disabled={start.isPending}>
            Cancel
          </Button>
          <Button onClick={() => start.mutate()} disabled={!data || blocked !== null || start.isPending} data-testid="rollback-confirm">
            {start.isPending ? "Starting…" : "Restore previous file"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
