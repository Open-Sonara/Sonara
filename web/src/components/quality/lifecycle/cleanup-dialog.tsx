"use client";

/**
 * Sonara Quality (Phase 36), QL: a backup cleanup (§52.22). A preview job lists what could go and what stays (and
 * why); nothing is deleted without an explicit confirmation, and a large cleanup needs an administrator.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import { cleanupConfirmation, cleanupPlanOf, keepReasonLabel, keptByReason, lifecycleApi } from "@/lib/quality/lifecycle";
import { formatBytes } from "@/lib/utils/format";

const RUNNING = ["queued", "running"];

export function BackupCleanupDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const [expiredOnly, setExpiredOnly] = useState(true);
  const [includeFailed, setIncludeFailed] = useState(true);
  const [jobId, setJobId] = useState<UUID | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const start = useMutation({
    mutationFn: () => lifecycleApi.cleanupPreview({ expired_only: expiredOnly, include_failed: includeFailed }),
    onSuccess: ({ job }) => setJobId(job.id),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the preview.")),
  });
  const job = useQuery({
    queryKey: qualityKeys.job(jobId ?? "none"),
    queryFn: () => qualityJobsApi.get(jobId as UUID),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && RUNNING.includes(q.state.data.state) ? 1500 : false),
  });
  const plan = cleanupPlanOf(job.data);
  const confirmation = plan ? cleanupConfirmation(plan, user) : null;
  const run = useMutation({
    mutationFn: () => lifecycleApi.cleanupConfirm(jobId as UUID, Boolean(plan?.large)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qualityKeys.backups });
      toast.success("The cleanup runs in the background", { description: "Each backup is checked again just before it’s deleted." });
      finish();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the cleanup.")),
  });
  // Closing by hand waits for a cleanup being started; one that went through closes the dialog itself.
  const finish = () => {
    setJobId(null);
    setConfirmed(false);
    onOpenChange(false);
  };
  const close = (next: boolean) => {
    if (run.isPending) return;
    if (!next) finish();
    else onOpenChange(next);
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="backup-cleanup">
        <DialogHeader>
          <DialogTitle>Clean up backups</DialogTitle>
          <DialogDescription>Deleting a backup frees its space, and the file it holds can’t be restored afterwards. The preview changes nothing.</DialogDescription>
        </DialogHeader>
        {jobId === null ? (
          <div className="grid gap-3">
            <div className="flex items-start gap-2">
              <Checkbox id="cleanup-expired-only" checked={expiredOnly} onCheckedChange={(v) => setExpiredOnly(v === true)} />
              <label htmlFor="cleanup-expired-only" className="text-sm">
                Only backups whose retention ended
              </label>
            </div>
            <div className="flex items-start gap-2">
              <Checkbox id="cleanup-include-failed" checked={includeFailed} onCheckedChange={(v) => setIncludeFailed(v === true)} />
              <label htmlFor="cleanup-include-failed" className="text-sm">
                Include backups that failed their check
              </label>
            </div>
            <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
              <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
              <span>
                A backup stays while it’s protected, its replacement is missing or failed its integrity check, it’s the recording’s only copy, it’s a preserved original,
                or an upgrade or restore of the recording is in progress.
              </span>
            </p>
            <Button className="justify-self-start" onClick={() => start.mutate()} disabled={start.isPending} data-testid="backup-cleanup-start">
              {start.isPending ? "Starting…" : "Preview the cleanup"}
            </Button>
          </div>
        ) : job.isError ? (
          <ErrorState error={job.error} title="Couldn’t load the preview" onRetry={() => void job.refetch()} />
        ) : !job.data || RUNNING.includes(job.data.state) ? (
          <p className="text-sm text-muted-foreground" aria-live="polite">
            Checking each backup…
          </p>
        ) : !plan ? (
          <p className="text-sm text-destructive" role="alert">
            {job.data.error ?? "The preview didn’t finish. Start it again."}
          </p>
        ) : (
          <div className="grid gap-3" data-testid="backup-cleanup-preview">
            <p className="text-sm">
              {plan.count === 0
                ? "No backup can be deleted now."
                : `${plan.count.toLocaleString("en-US")} backup${plan.count === 1 ? "" : "s"} can be deleted (${formatBytes(plan.bytes)}).`}
              {plan.kept_count > 0 && ` ${plan.kept_count.toLocaleString("en-US")} stay:`}
            </p>
            {plan.kept_count > 0 && (
              <ul className="grid gap-0.5 text-sm text-muted-foreground">
                {keptByReason(plan).map(([reason, n]) => (
                  <li key={reason}>
                    {keepReasonLabel(reason)}: {n.toLocaleString("en-US")}
                  </li>
                ))}
              </ul>
            )}
            {plan.count > 0 && confirmation && !confirmation.allowed && (
              <p className="text-sm text-muted-foreground">
                {confirmation.needsLarge
                  ? `More than ${plan.confirm_over.toLocaleString("en-US")} backups at once: an administrator confirms a cleanup this large.`
                  : "Deleting backups needs the “Manage quality” permission."}
              </p>
            )}
            {plan.count > 0 && confirmation?.allowed && (
              <div className="flex items-start gap-2">
                <Checkbox id="cleanup-confirm" checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} />
                <label htmlFor="cleanup-confirm" className="text-sm text-pretty">
                  Delete {plan.count.toLocaleString("en-US")} backup{plan.count === 1 ? "" : "s"} ({formatBytes(plan.bytes)}). The files they hold can’t be restored
                  afterwards.
                </label>
              </div>
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => close(false)} disabled={run.isPending}>
            Close
          </Button>
          {plan && plan.count > 0 && confirmation?.allowed && (
            <Button variant="destructive" onClick={() => run.mutate()} disabled={!confirmed || run.isPending} data-testid="backup-cleanup-confirm">
              {run.isPending ? "Deleting…" : "Delete backups"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
