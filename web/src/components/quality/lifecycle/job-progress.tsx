"use client";

/**
 * Sonara Quality (Phase 36), QL: an upgrade or rollback in progress on one recording (its step in words, how far it
 * got, what it waits for) with Cancel for an upgrade that hasn't switched files yet.
 */
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { canCancelUpgrade, jobPercent, jobStatusText } from "@/lib/quality/lifecycle";
import type { QualityJob } from "@/lib/quality/types";

export function LifecycleJobProgress({ job, onCancel, cancelling = false }: { job: QualityJob; onCancel?: (job: QualityJob) => void; cancelling?: boolean }) {
  const percent = jobPercent(job);
  const title = job.kind === "rollback" ? "Restoring the previous file" : "Upgrade in progress";
  const status = jobStatusText(job);
  return (
    <div className="grid gap-2 rounded-xl border bg-muted/30 p-3" data-testid="lifecycle-job">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">{title}</p>
        {onCancel && canCancelUpgrade(job) && (
          <Button variant="outline" size="sm" onClick={() => onCancel(job)} disabled={cancelling}>
            {cancelling ? "Cancelling…" : "Cancel upgrade"}
          </Button>
        )}
      </div>
      <p className="text-sm text-muted-foreground" aria-live="polite">
        {status}
      </p>
      {percent !== null && job.state !== "waiting" && <Progress value={percent} aria-label={`${title}: ${percent}%`} />}
    </div>
  );
}
