"use client";

/**
 * Sonara Time Machine (Phase 41), W2: a saved Historical Rewind (`/time-machine/rewind/[id]`): the report as it was
 * saved. "Generate again" builds the same period from your history now and compares the two; the new one can be saved
 * as a new report (the saved one stays) or replace this one (after confirming). Delete removes the saved report only.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, RefreshCw, Rewind, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { historicalRewindApi, historicalRewindKeys, isJobAnswer, jobReport, jobReportId, regenerateSpec, reportTitle, type HistoricalReport } from "@/lib/timemachine/rewind";
import { formatDateTime } from "@/lib/utils/format";
import { LoadError, SectionHeading, useJobSettled } from "../w2/common";
import { HeadlineComparison, ReportView } from "./report-view";

function Regenerated({ saved, fresh, jobId, onDone }: { saved: HistoricalReport; fresh: HistoricalReport; jobId: string | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [confirm, setConfirm] = useState(false);
  const [saveJob, setSaveJob] = useState<string | null>(null);
  const spec = regenerateSpec(saved) ?? "";
  const finish = (id: string, replaced: boolean) => {
    void queryClient.invalidateQueries({ queryKey: historicalRewindKeys.all });
    toast.success(replaced ? "Replaced with the new report" : "Saved as a new report");
    onDone();
    if (!replaced) router.push(`/time-machine/rewind/${id}`);
  };
  const save = useMutation({
    mutationFn: (replace: boolean) =>
      historicalRewindApi.save({ period: spec, label: saved.label ?? undefined, job_id: jobId ?? undefined, ...(replace ? { replace_id: saved.id ?? undefined, confirm_replace: true } : {}) }),
    onSuccess: (answer, replace) => {
      if (isJobAnswer(answer)) setSaveJob(answer.job.id);
      else finish(answer.id ?? saved.id ?? "", replace);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save it.")),
  });
  useJobSettled(saveJob, (job) => {
    setSaveJob(null);
    const id = jobReportId(job.result);
    if (job.status === "completed" && id) finish(id, id === saved.id);
    else toast.error(job.error || "Couldn’t save it.");
  });
  const busy = save.isPending || Boolean(saveJob);
  return (
    <section className="grid min-w-0 gap-3 rounded-xl border bg-card p-3" aria-labelledby="tm-rewind-again" data-testid="timemachine-rewind-regenerated">
      <h3 id="tm-rewind-again" className="text-base font-semibold tracking-tight">
        Generated again from your history now
      </h3>
      <HeadlineComparison before={saved} after={fresh} beforeLabel="Saved" afterLabel="Now" caption={`Saved on ${saved.created_at ? formatDateTime(saved.created_at) : "an earlier day"}, and now`} />
      {fresh.available ? (
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => save.mutate(false)} disabled={busy} data-testid="timemachine-rewind-save-new">
            Save as a new report
          </Button>
          <Button variant="outline" onClick={() => setConfirm(true)} disabled={busy} data-testid="timemachine-rewind-replace">
            Replace the saved one
          </Button>
          <Button variant="ghost" onClick={onDone} disabled={busy}>
            Keep only the saved one
          </Button>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">There isn’t enough listening in this period now for a Rewind, so it can’t be saved again.</p>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Replace the saved report?"
        description="The saved report becomes the new one, and what it showed before is gone. To keep both, save it as a new report instead."
        confirmLabel="Replace"
        destructive
        onConfirm={() => save.mutate(true)}
      />
    </section>
  );
}

export function SavedRewind({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const report = useQuery({ queryKey: historicalRewindKeys.report(id), queryFn: () => historicalRewindApi.get(id), retry: retryUnlessDisabled });
  const [fresh, setFresh] = useState<HistoricalReport | null>(null);
  const [freshJob, setFreshJob] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const regenerate = useMutation({
    mutationFn: () => historicalRewindApi.generate(report.data ? (regenerateSpec(report.data) ?? "") : ""),
    onSuccess: (answer) => {
      if (isJobAnswer(answer)) setJobId(answer.job.id);
      else {
        setFresh(answer);
        setFreshJob(null);
      }
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t generate it again.")),
  });
  useJobSettled(jobId, (job) => {
    setJobId(null);
    const built = jobReport(job.result);
    if (job.status === "completed" && built) {
      setFresh(built);
      setFreshJob(job.id);
    } else toast.error(job.error || "Couldn’t generate it again.");
  });
  const remove = useMutation({
    mutationFn: () => historicalRewindApi.remove(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: historicalRewindKeys.all });
      toast.success("Deleted the saved report");
      router.push("/time-machine/rewind");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete it.")),
  });
  const back = (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href="/time-machine/rewind">
        <ArrowLeft aria-hidden /> Historical Rewind
      </Link>
    </Button>
  );
  if (report.isPending) {
    return (
      <LoadingRegion label="Loading the saved Rewind">
        <ListSkeleton rows={5} />
      </LoadingRegion>
    );
  }
  if (report.isError) {
    return (
      <div className="grid gap-4">
        {back}
        {isApiError(report.error) && report.error.status === 404 ? (
          <EmptyState icon={Rewind} title="Saved Rewind not found" description="It may have been deleted." />
        ) : (
          <LoadError error={report.error} title="Couldn’t load the saved Rewind" onRetry={() => void report.refetch()} />
        )}
      </div>
    );
  }
  const r = report.data;
  const busy = regenerate.isPending || Boolean(jobId);
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-rewind-saved-report">
      {back}
      <SectionHeading
        title={reportTitle(r)}
        description={r.created_at ? `Saved ${formatDateTime(r.created_at)}; it stays as it was saved.` : undefined}
        actions={
          <>
            <Button variant="outline" onClick={() => regenerate.mutate()} disabled={busy || !regenerateSpec(r)} data-testid="timemachine-rewind-regenerate">
              <RefreshCw aria-hidden /> {busy ? "Generating…" : "Generate again"}
            </Button>
            <ShareButton subject={{ kind: "rewind", id }} name={reportTitle(r)} />
            <Button variant="ghost" onClick={() => setDeleting(true)} data-testid="timemachine-rewind-delete">
              <Trash2 aria-hidden /> Delete
            </Button>
          </>
        }
      />
      {jobId && (
        <p className="text-sm text-muted-foreground" role="status">
          This period is long, so it’s being built in the background. The comparison shows here when it’s ready.
        </p>
      )}
      {fresh && <Regenerated saved={r} fresh={fresh} jobId={freshJob} onDone={() => setFresh(null)} />}
      <ReportView report={r} />
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title="Delete this saved Rewind?"
        description="Only this saved report is deleted. Your listening history isn’t changed."
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </div>
  );
}
