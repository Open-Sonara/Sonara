"use client";

/**
 * Sonara Migration (Phase 38), MX: a job's page (`/migration/jobs/[id]`): its state, live progress (refreshed by the
 * `migration` channel's throttled events), the measured speed and the time left once measured, pause, resume, cancel
 * and retry, the preview to approve with its warnings and destructive operations, its categories and stages, what
 * to do next once it has finished (open reviews, follow-up automation, imported monitoring to start), and the other
 * builders' panels in `JOB_PARTS` order (Report, Audio files, Follow-up automation, Imported monitoring, Smart
 * playlist rules, Compare with backups (Phase 40), Roll back), each only where it applies to the job.
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ListChecks, PauseCircle, Workflow } from "lucide-react";
import type { ReactNode } from "react";
import Link from "next/link";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { followupDue, migrationAutomationApi, migrationAutomationKeys, monitoringItemsText, monitoringReviewable, waitingKinds } from "@/lib/migration/automation";
import { centerApi, centerKeys, plural } from "@/lib/migration/center";
import { JOB_ACTIVE, type JobView } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { availableParts, JOB_PARTS } from "./parts";
import { ApprovalPanel, PreviewView } from "./preview";
import { CategoryTable, JobControls } from "./job-controls";
import { JobCounters, JobProgress, JobStateBadge, PartPanel, Section, useCanManage } from "./shared";

const MAKING_PREVIEW = new Set(["validate", "discover", "preview"]);

/** The anchor of a part's panel on this page (`PartPanel` ids). */
const partAnchor = (heading: string) => `#part-${heading.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;

function NextStep({ icon: Icon, children, testId }: { icon: typeof ListChecks; children: ReactNode; testId: string }) {
  return (
    <li className="flex items-start gap-2 text-sm" data-testid={testId}>
      <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="min-w-0 text-pretty">{children}</span>
    </li>
  );
}

const linkClass = "font-medium underline underline-offset-4";

/**
 * What waits for someone after a migration: decisions in the review queue, held-back automation to review and imported
 * monitoring that stays paused until started. While the job runs, only the reviews (the queue fills as it goes).
 */
function NextSteps({ job }: { job: JobView }) {
  const finished = !JOB_ACTIVE.includes(job.state);
  // the same query as the Imported monitoring panel below, so it's read once
  const monitoring = useQuery({ queryKey: migrationAutomationKeys.monitoring(job.id), queryFn: () => migrationAutomationApi.monitoring(job.id), enabled: monitoringReviewable(job), retry: false });
  const waiting = monitoring.data ? waitingKinds(monitoring.data.items) : [];
  const followup = followupDue(job);
  const steps: ReactNode[] = [];
  if (job.open_reviews > 0) {
    steps.push(
      <NextStep key="reviews" icon={ListChecks} testId="next-reviews">
        {plural(job.open_reviews, "item")} from this migration {job.open_reviews === 1 ? "needs" : "need"} a decision.{" "}
        <Link href={`/migration/reviews?job_id=${job.id}`} className={linkClass}>
          Review them
        </Link>
      </NextStep>,
    );
  }
  if (followup) {
    const deferred = Object.values(job.counters.deferred ?? {}).reduce((total, n) => total + (Number.isFinite(n) ? n : 0), 0);
    steps.push(
      <NextStep key="followup" icon={Workflow} testId="next-followup">
        {deferred > 0
          ? `${plural(deferred, "event")} ${deferred === 1 ? "was" : "were"} held back while importing: choose the workflows that receive them.`
          : "What this migration imported doesn’t start automatic monitoring or acquisitions until you review the follow-up."}{" "}
        <a href={partAnchor("Follow-up automation")} className={linkClass}>
          Review the follow-up
        </a>
      </NextStep>,
    );
  }
  if (waiting.length > 0 && monitoring.data) {
    steps.push(
      <NextStep key="monitoring" icon={PauseCircle} testId="next-monitoring">
        Imported monitoring waits, paused: {monitoringItemsText(monitoring.data.items, waiting)}.{" "}
        <a href={partAnchor("Imported monitoring")} className={linkClass}>
          Start it when you’re ready
        </a>
      </NextStep>,
    );
  }
  if (steps.length > 0) {
    return (
      <Section id="job-next" title={finished ? "What to do next" : "Waiting for your decision"}>
        <ul className="grid gap-2" data-testid="job-next-steps">
          {steps}
        </ul>
      </Section>
    );
  }
  // a finished migration says so when nothing waits, once the monitoring check has answered
  const imported = (job.kind === "import" || job.kind === "sync") && job.approved_at !== null;
  const monitoringKnown = !monitoringReviewable(job) || monitoring.isSuccess;
  if (!finished || !imported || !monitoringKnown) return null;
  return (
    <Section id="job-next" title="What to do next">
      <p className="text-sm text-muted-foreground" data-testid="next-nothing">
        Nothing waits for you: no decisions, held-back automation or paused monitoring.
      </p>
    </Section>
  );
}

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

      <NextSteps job={j} />

      {m && m.categories.length > 0 && (
        <Section id="job-categories" title="What it imports">
          <CategoryTable categories={m.categories} />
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
