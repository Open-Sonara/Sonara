"use client";

/**
 * Sonara Migration (Phase 38), MX: pause, resume, cancel and retry for a job (the server checks who may), and the
 * table of a job's categories with their stages and counters.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, RotateCcw, Square } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import type { CategoryMetrics, CategoryRunState } from "@/lib/migration/center";
import type { JobState, JobView } from "@/lib/migration/types";
import { formatBytes } from "@/lib/utils/format";

const PAUSABLE: readonly JobState[] = ["queued", "running", "waiting"];
const CANCELLABLE: readonly JobState[] = ["queued", "running", "pausing", "paused", "waiting", "ready"];
const RETRYABLE: readonly JobState[] = ["completed_with_errors", "failed"];

export function JobControls({ job }: { job: Pick<JobView, "id" | "state" | "kind"> }) {
  const queryClient = useQueryClient();
  const [cancelling, setCancelling] = useState(false);
  const done = (message: string) => {
    toast.success(message);
    void queryClient.invalidateQueries({ queryKey: migrationKeys.job(job.id) });
    void queryClient.invalidateQueries({ queryKey: migrationKeys.jobs });
    void queryClient.invalidateQueries({ queryKey: migrationKeys.overview });
  };
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "cancel" | "retry") => migrationApi[action](job.id),
    onSuccess: (_, action) =>
      done(
        {
          pause: "Pausing: it stops after the current batch.",
          resume: "Resumed: it continues where it stopped.",
          cancel: "Cancelled. What was imported stays; you can roll it back.",
          retry: "Running what failed again.",
        }[action],
      ),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const busy = act.isPending;
  return (
    <div className="flex flex-wrap gap-2" data-testid="job-controls">
      {PAUSABLE.includes(job.state) && (
        <Button variant="outline" onClick={() => act.mutate("pause")} disabled={busy}>
          <Pause aria-hidden /> Pause
        </Button>
      )}
      {job.state === "paused" && (
        <Button variant="outline" onClick={() => act.mutate("resume")} disabled={busy}>
          <Play aria-hidden /> Resume
        </Button>
      )}
      {RETRYABLE.includes(job.state) && (job.kind === "import" || job.kind === "sync") && (
        <Button variant="outline" onClick={() => act.mutate("retry")} disabled={busy}>
          <RotateCcw aria-hidden /> Retry what failed
        </Button>
      )}
      {CANCELLABLE.includes(job.state) && (
        <Button variant="destructive" onClick={() => setCancelling(true)} disabled={busy}>
          <Square aria-hidden /> Cancel
        </Button>
      )}
      <ConfirmDialog
        open={cancelling}
        onOpenChange={setCancelling}
        title="Cancel this migration?"
        description="It stops after the current batch. What was already imported stays in Sonara (you can roll it back), and the source isn’t changed."
        confirmLabel="Cancel the migration"
        destructive
        onConfirm={() => act.mutateAsync("cancel")}
      />
    </div>
  );
}

const STATE_LABELS: Record<CategoryRunState, string> = {
  pending: "Waiting",
  running: "Running",
  completed: "Done",
  completed_with_errors: "Done with problems",
  failed: "Failed",
  skipped: "Skipped",
  cancelled: "Cancelled",
};

const STATE_TONES: Record<CategoryRunState, "good" | "warning" | "bad" | "neutral"> = {
  pending: "neutral",
  running: "neutral",
  completed: "good",
  completed_with_errors: "warning",
  failed: "bad",
  skipped: "neutral",
  cancelled: "neutral",
};

export function CategoryTable({ categories }: { categories: CategoryMetrics[] }) {
  if (categories.length === 0) return null;
  return (
    <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint] [&>[data-slot=table-container]]:overflow-visible" role="region" aria-label="Progress per category" tabIndex={0}>
      <Table>
        <caption className="sr-only">Progress per category</caption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">What</TableHead>
            <TableHead scope="col">State</TableHead>
            <TableHead scope="col" className="text-right">
              Read
            </TableHead>
            <TableHead scope="col" className="text-right">
              Imported
            </TableHead>
            <TableHead scope="col" className="text-right">
              Matched
            </TableHead>
            <TableHead scope="col" className="text-right">
              Skipped
            </TableHead>
            <TableHead scope="col" className="text-right">
              To review
            </TableHead>
            <TableHead scope="col" className="text-right">
              Failed
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {categories.map((c) => (
            <TableRow key={c.category} data-testid="category-row" data-category={c.category}>
              <TableCell className="font-medium">
                {c.label}
                {c.expected !== null && <span className="block text-xs font-normal text-muted-foreground">{c.expected.toLocaleString("en-US")} expected</span>}
                {c.bytes > 0 && <span className="block text-xs font-normal text-muted-foreground">{formatBytes(c.bytes)} transferred</span>}
                {c.unavailable && <span className="block text-xs font-normal text-muted-foreground">{c.unavailable}</span>}
                {c.error && <span className="block text-xs font-normal text-destructive">{c.error}</span>}
              </TableCell>
              <TableCell>
                <ToneBadge tone={STATE_TONES[c.state]}>{STATE_LABELS[c.state]}</ToneBadge>
              </TableCell>
              <TableCell className="text-right tabular-nums">{c.discovered.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{c.imported.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{c.matched.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{c.skipped.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{c.review.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{c.failed.toLocaleString("en-US")}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
