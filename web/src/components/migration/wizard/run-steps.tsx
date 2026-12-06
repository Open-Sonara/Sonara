"use client";

/**
 * Sonara Migration (Phase 38), MX: the wizard's run stages (§54.5): making the preview (a dry run that writes nothing),
 * reading its warnings and what can't be imported, approving it, following the progress (pause, resume, cancel), the
 * results, what waits for review, and optional synchronization (MP's part).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { centerApi, centerKeys, plural } from "@/lib/migration/center";
import { CATEGORY_LABELS, JOB_ACTIVE, type JobView } from "@/lib/migration/types";
import { CategoryTable, JobControls } from "../job-controls";
import { availableParts, PLAN_PARTS } from "../parts";
import { Sync } from "../parts/portable";
import { ApprovalPanel, PreviewView } from "../preview";
import { JobCounters, JobProgress, JobStateBadge, PartPanel, useCanManage } from "../shared";
import { enabledCategories } from "../plans";
import type { StepProps } from "./setup-steps";

export interface RunStepProps extends StepProps {
  jobId: UUID | null;
}

function useJob(jobId: UUID | null) {
  return useQuery({
    queryKey: migrationKeys.job(jobId ?? ""),
    queryFn: () => migrationApi.job(jobId as string),
    enabled: Boolean(jobId),
    refetchInterval: (q) => (q.state.data && JOB_ACTIVE.includes(q.state.data.state) && q.state.data.state !== "ready" ? 3_000 : false),
  });
}

function JobLink({ id }: { id: UUID }) {
  return (
    <Link href={`/migration/jobs/${id}`} className="text-sm underline-offset-4 hover:underline">
      Open the migration’s page
    </Link>
  );
}

export function PreviewStep({ plan, advance, busy }: RunStepProps) {
  const cats = enabledCategories(plan);
  return (
    <div className="grid gap-4">
      <p className="text-sm">
        Sonara reads the source and works out what would be imported, matched, skipped and what can’t be imported. It writes nothing to your library and changes nothing in the source.
      </p>
      <p className="text-sm text-muted-foreground">Importing: {cats.map((c) => CATEGORY_LABELS[c]).join(", ") || "nothing chosen"}.</p>
      <div>
        <Button onClick={() => advance()} disabled={busy || cats.length === 0}>
          <Eye aria-hidden /> Make the preview
        </Button>
      </div>
    </div>
  );
}

/**
 * Making the preview: the plan's job is created, and its preview (which writes nothing) is made in the background.
 * When this plan's migration is already in progress, that one is used; another plan's migration of the same source
 * keeps the server's refusal.
 */
/** The draft's preview job: a new one, or the plan's own one already waiting. One waiting for approval is previewed
 * again, since an earlier step may have changed since its preview was made. */
export async function createPreviewJob(planId: UUID): Promise<UUID> {
  try {
    return (await migrationApi.createJob(planId)).id;
  } catch (error) {
    const running = isApiError(error) && error.status === 409 ? error.details?.job_id : null;
    if (typeof running !== "string") throw error;
    const job = await migrationApi.job(running);
    if (job.plan_id !== planId) throw error;
    if (job.state === "ready" && !job.approved_at) await migrationApi.previewAgain(job.id);
    return running;
  }
}

export function useCreatePreviewJob(planId: UUID) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => createPreviewJob(planId),
    onSuccess: (jobId) => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.job(jobId) });
      void queryClient.invalidateQueries({ queryKey: migrationKeys.preview(jobId) });
      void queryClient.invalidateQueries({ queryKey: centerKeys.wizard(planId) });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
}

function Waiting({ job }: { job: JobView }) {
  if (job.state === "failed" || job.state === "cancelled") {
    return (
      <div role="alert" className="grid gap-1 rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
        <p className="font-medium">The preview couldn’t be made.</p>
        {job.error && <p>{job.error}</p>}
      </div>
    );
  }
  return (
    <p role="status" className="rounded-xl border p-3 text-sm">
      Making the preview… Sonara is reading the source without importing anything. You can leave this page and come back.
    </p>
  );
}

export function WarningsStep({ plan, jobId, advance, busy }: RunStepProps) {
  const job = useJob(jobId);
  const create = useCreatePreviewJob(plan.id);
  const ready = job.data?.state === "ready";
  const preview = useQuery({ queryKey: migrationKeys.preview(jobId ?? ""), queryFn: () => migrationApi.preview(jobId as string), enabled: Boolean(jobId) && ready, retry: false });
  const [read, setRead] = useState(false);
  const stale = job.data && !JOB_ACTIVE.includes(job.data.state) && !job.data.approved_at;
  if (!jobId || stale) {
    return (
      <div className="grid gap-3">
        <p className="text-sm">{jobId ? "That preview can’t be used any more. Make it again." : "The preview hasn’t been made yet."}</p>
        <div>
          <Button onClick={() => create.mutate()} disabled={create.isPending}>
            <Eye aria-hidden /> Make the preview
          </Button>
        </div>
      </div>
    );
  }
  if (job.isPending) return <ListSkeleton rows={2} />;
  if (job.isError) return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  if (!ready) {
    if (job.data.approved_at) return <p className="text-sm">This preview was approved already.</p>;
    return <Waiting job={job.data} />;
  }
  if (preview.isPending) {
    return (
      <LoadingRegion label="Loading the preview">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  }
  if (preview.isError) return <ErrorState error={preview.error} onRetry={() => void preview.refetch()} />;
  return (
    <div className="grid gap-4">
      <PreviewView preview={preview.data} />
      <label className="flex items-start gap-2 text-sm">
        <Checkbox checked={read} onCheckedChange={(v) => setRead(v === true)} className="mt-0.5" />
        <span>I’ve read the warnings and what can’t be imported.</span>
      </label>
      <div>
        <Button onClick={() => advance({ job_id: jobId, acknowledged: true })} disabled={busy || !read}>
          Continue
        </Button>
      </div>
    </div>
  );
}

export function ConfirmStep({ jobId, advance, busy }: RunStepProps) {
  const canManage = useCanManage();
  const job = useJob(jobId);
  const ready = job.data?.state === "ready";
  const preview = useQuery({ queryKey: migrationKeys.preview(jobId ?? ""), queryFn: () => migrationApi.preview(jobId as string), enabled: Boolean(jobId) && ready, retry: false });
  if (!jobId) return <p className="text-sm">Make the preview first.</p>;
  if (job.isPending) return <ListSkeleton rows={2} />;
  if (job.isError) return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  if (job.data.approved_at) {
    return (
      <div className="grid gap-3">
        <p className="text-sm">Approved.</p>
        <div>
          <Button onClick={() => advance({ job_id: jobId })} disabled={busy}>
            Continue
          </Button>
        </div>
      </div>
    );
  }
  if (!ready) return <Waiting job={job.data} />;
  if (preview.isPending) return <ListSkeleton rows={2} />;
  if (preview.isError) return <ErrorState error={preview.error} onRetry={() => void preview.refetch()} />;
  const totals = preview.data.preview.totals;
  return (
    <div className="grid gap-4">
      <p className="text-sm">
        Approving starts the migration. {typeof totals.records === "number" ? `${plural(totals.records, "record")} will be read. ` : ""}
        Everything it creates is recorded, so it can be rolled back later; the source is never changed.
      </p>
      <ApprovalPanel job={job.data} preview={preview.data} canManage={canManage} onApproved={() => advance({ job_id: jobId })} />
    </div>
  );
}

export function ProgressStep({ jobId, advance, busy }: RunStepProps) {
  const job = useJob(jobId);
  const metrics = useQuery({ queryKey: centerKeys.metrics(jobId ?? ""), queryFn: () => centerApi.metrics(jobId as string), enabled: Boolean(jobId), refetchInterval: (q) => (q.state.data?.state === "running" ? 5_000 : false) });
  if (!jobId) return <p className="text-sm">Approve the preview first.</p>;
  if (job.isPending || metrics.isPending) return <ListSkeleton rows={2} />;
  if (job.isError) return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  if (metrics.isError) return <ErrorState error={metrics.error} onRetry={() => void metrics.refetch()} />;
  const finished = !JOB_ACTIVE.includes(job.data.state);
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <JobStateBadge state={job.data.state} waitingFor={job.data.waiting_for} />
        <JobLink id={jobId} />
      </div>
      {!finished && <JobProgress metrics={metrics.data} label="Migration" />}
      <JobCounters metrics={metrics.data} />
      {!finished && (
        <>
          <JobControls job={job.data} />
          <p className="text-sm text-muted-foreground">You can leave this page: the migration keeps running, and you get a notification when it finishes.</p>
        </>
      )}
      <div>
        <Button onClick={() => advance({ job_id: jobId })} disabled={busy || !finished}>
          See the results
        </Button>
      </div>
    </div>
  );
}

export function ResultsStep({ jobId, advance, busy }: RunStepProps) {
  const metrics = useQuery({ queryKey: centerKeys.metrics(jobId ?? ""), queryFn: () => centerApi.metrics(jobId as string), enabled: Boolean(jobId) });
  if (!jobId) return null;
  if (metrics.isPending) return <ListSkeleton rows={2} />;
  if (metrics.isError) return <ErrorState error={metrics.error} onRetry={() => void metrics.refetch()} />;
  const m = metrics.data;
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <JobStateBadge state={m.state} waitingFor={m.waiting_for} />
        <JobLink id={jobId} />
      </div>
      <JobCounters metrics={m} />
      <CategoryTable categories={m.categories} />
      <div>
        <Button onClick={() => advance({ job_id: jobId })} disabled={busy}>
          Continue
        </Button>
      </div>
    </div>
  );
}

export function ReviewStep({ jobId, advance, busy }: RunStepProps) {
  const job = useJob(jobId);
  if (!jobId) return null;
  if (job.isPending) return <ListSkeleton rows={1} />;
  if (job.isError) return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  const open = job.data.open_reviews;
  return (
    <div className="grid gap-4">
      {open > 0 ? (
        <p className="text-sm">
          {plural(open, "item")} couldn’t be decided automatically.{" "}
          <Link href={`/migration/reviews?job_id=${jobId}`} className="font-medium underline-offset-4 hover:underline">
            Review them
          </Link>{" "}
          now or later: your decisions are kept for every later run.
        </p>
      ) : (
        <p className="text-sm">Nothing is waiting for a decision.</p>
      )}
      <div>
        <Button onClick={() => advance({ job_id: jobId })} disabled={busy}>
          Continue
        </Button>
      </div>
    </div>
  );
}

export function SyncStep({ plan, source, advance, busy }: RunStepProps) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const queryClient = useQueryClient();
  const part = availableParts(PLAN_PARTS, user).find((p) => p === Sync);
  return (
    <div className="grid gap-4">
      {source?.credential_missing && (
        <p role="alert" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="sync-no-credential">
          This source’s credential was deleted when the migration finished, so it can’t be synchronized yet.{" "}
          <Link href={`/migration/sources/${source.id}`} className="font-medium underline underline-offset-4">
            Give it a new one on the source’s page
          </Link>
          , then synchronize from Saved configurations.
        </p>
      )}
      {part ? (
        <PartPanel heading={part.heading}>
          <part.Component plan={plan} source={source} canManage={canManage} onSaved={(next) => queryClient.setQueryData(migrationKeys.plan(plan.id), next)} />
        </PartPanel>
      ) : (
        <p className="text-sm">This source can be synchronized: run this configuration again from Saved configurations whenever you like, and only what changed since is imported.</p>
      )}
      <div>
        <Button onClick={() => advance({})} disabled={busy}>
          Finish
        </Button>
      </div>
    </div>
  );
}
