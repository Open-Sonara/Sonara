"use client";

/**
 * Sonara Migration (Phase 38), MX: a job's page (`/migration/jobs/[id]`): its state, live progress (refreshed by the
 * `migration` channel's throttled events), the measured speed and the time left once measured, pause, resume, cancel
 * and retry, the preview to approve with its warnings and destructive operations, its categories and stages, what
 * waits for review, and the other builders' panels (report, follow-up automation, rollback…) once they work.
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ListChecks } from "lucide-react";
import Link from "next/link";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { centerApi, centerKeys, plural } from "@/lib/migration/center";
import { JOB_ACTIVE } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { availableParts, JOB_PARTS } from "./parts";
import { ApprovalPanel, PreviewView } from "./preview";
import { CategoryTable, JobControls } from "./job-controls";
import { JobCounters, JobProgress, JobStateBadge, PartPanel, Section, useCanManage } from "./shared";

const MAKING_PREVIEW = new Set(["validate", "discover", "preview"]);

export function JobDetail({ id }: { id: string }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const job = useQuery({ queryKey: migrationKeys.job(id), queryFn: () => migrationApi.job(id), refetchInterval: (q) => (q.state.data && JOB_ACTIVE.includes(q.state.data.state) ? 10_000 : false) });
  const metrics = useQuery({ queryKey: centerKeys.metrics(id), queryFn: () => centerApi.metrics(id), enabled: job.isSuccess, refetchInterval: (q) => (q.state.data?.state === "running" ? 5_000 : false) });
  const ready = job.data?.state === "ready";
  const preview = useQuery({ queryKey: migrationKeys.preview(id), queryFn: () => migrationApi.preview(id), enabled: ready, retry: false });

  if (job.isPending) {
    return (
      <LoadingRegion label="Loading the migration">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (job.isError) {
    if (isApiError(job.error) && job.error.status === 404) return <EmptyState title="Migration not found" description="It doesn’t exist, or it isn’t yours." action={<Link href="/migration/jobs">Active jobs</Link>} />;
    return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  }
  const j = job.data;
  const m = metrics.data;
  const title = m?.plan?.name ?? m?.source?.name ?? "Migration";
  const parts = availableParts(JOB_PARTS, user);
  const makingPreview = j.state !== "ready" && !j.approved_at && j.step !== null && MAKING_PREVIEW.has(j.step) && JOB_ACTIVE.includes(j.state);

  return (
    <div className="grid gap-6" data-testid="migration-job">
      <div className="grid gap-2">
        <Link href="/migration/jobs" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
          <ArrowLeft className="size-4" aria-hidden /> Active jobs
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="min-w-0 flex-1 text-xl font-semibold tracking-tight">{title}</h2>
          <JobStateBadge state={j.state} waitingFor={j.waiting_for} />
        </div>
        <p className="text-sm text-muted-foreground">
          {m?.source ? `From ${m.source.name}${m.source.adapter_name && m.source.adapter_name !== m.source.name ? ` (${m.source.adapter_name})` : ""}` : ""}
          {` · Started ${formatDateTime(j.started_at ?? j.created_at)}`}
          {j.finished_at ? ` · Finished ${formatDateTime(j.finished_at)}` : ""}
        </p>
        {j.error && (
          <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
            {j.error}
          </p>
        )}
        <JobControls job={j} />
      </div>

      {makingPreview && (
        <div role="status" className="rounded-xl border p-4 text-sm">
          Making the preview: Sonara is reading the source without importing anything. This page updates when it’s ready.
        </div>
      )}

      {ready && preview.data && (
        <Section id="job-preview" title="Preview" description="Look at what would happen, then approve it. Nothing has been imported yet.">
          <PreviewView preview={preview.data} />
          <ApprovalPanel job={j} preview={preview.data} canManage={canManage} />
        </Section>
      )}
      {ready && preview.isError && <ErrorState error={preview.error} onRetry={() => void preview.refetch()} />}

      {m && (j.approved_at || !ready) && !makingPreview && (
        <Section id="job-progress" title={JOB_ACTIVE.includes(j.state) ? "Progress" : "Results"}>
          {JOB_ACTIVE.includes(j.state) && <JobProgress metrics={m} label={title} />}
          <JobCounters metrics={m} />
          {m.quotas.length > 0 && (
            <ul className="grid gap-1 text-sm">
              {m.quotas.map((q, i) => (
                <li key={`${q.kind}-${i}`} className={q.active ? "font-medium" : "text-muted-foreground"}>
                  {q.text}
                </li>
              ))}
            </ul>
          )}
        </Section>
      )}

      {m && m.categories.length > 0 && (
        <Section id="job-categories" title="What it imports">
          <CategoryTable categories={m.categories} />
        </Section>
      )}

      {j.open_reviews > 0 && (
        <Section id="job-review" title="Waiting for your decision">
          <p className="flex flex-wrap items-center gap-2 text-sm">
            <ListChecks className="size-4 text-muted-foreground" aria-hidden />
            {plural(j.open_reviews, "item")} from this migration need a decision.
            <Link href={`/migration/reviews?job_id=${j.id}`} className="font-medium underline-offset-4 hover:underline">
              Review them
            </Link>
          </p>
        </Section>
      )}

      {parts.filter((part) => !part.appliesTo || part.appliesTo({ job: j, canManage })).map((part) => (
        <PartPanel key={part.heading} heading={part.heading}>
          <part.Component job={j} canManage={canManage} />
        </PartPanel>
      ))}
    </div>
  );
}
