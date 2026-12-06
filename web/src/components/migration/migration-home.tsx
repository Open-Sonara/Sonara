"use client";

/**
 * Sonara Migration (Phase 38), MX: the Migration center's Overview (`/migration`, §54.41): migrations in progress with
 * their measured progress (the time left only once enough measurements exist), those waiting for approval, recent
 * results, the review queue and connected sources. One's own migrations; administrators can switch to everyone's.
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowRightLeft, ChevronRight, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { centerApi, centerKeys, type JobMetrics, type JobSummary, plural, REVIEW_KIND_LABELS } from "@/lib/migration/center";
import type { ReviewKind } from "@/lib/migration/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { JobCounters, JobProgress, JobStateBadge, Section, StatTile, useCanManage } from "./shared";

function sourceLine(source: JobMetrics["source"] | JobSummary["source"]): string {
  if (!source) return "Source removed";
  return source.adapter_name && source.adapter_name !== source.name ? `${source.name} (${source.adapter_name})` : source.name;
}

function ActiveJob({ m }: { m: JobMetrics }) {
  const title = m.plan?.name ?? sourceLine(m.source);
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="active-job">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={`/migration/jobs/${m.job_id}`} className="min-w-0 flex-1 truncate font-semibold underline-offset-4 hover:underline">
          {title}
        </Link>
        <JobStateBadge state={m.state} waitingFor={m.waiting_for} />
      </div>
      <p className="text-sm text-muted-foreground">
        {sourceLine(m.source)}
        {m.plan ? ` · ${m.plan.mode === "advanced" ? "Advanced" : "Simple"} mode` : ""}
        {m.kind === "sync" ? " · Synchronization" : ""}
      </p>
      <JobProgress metrics={m} label={title} />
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
    </li>
  );
}

function SummaryRow({ j, approve }: { j: JobSummary; approve?: boolean }) {
  return (
    <li>
      <Link href={`/migration/jobs/${j.job_id}`} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border bg-card p-3 outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium">{j.plan_name ?? sourceLine(j.source)}</span>
          <span className="block text-sm text-muted-foreground">
            {approve
              ? j.preview_expires_at
                ? `Preview ready; it expires ${formatRelativeTime(j.preview_expires_at)}`
                : "Preview ready"
              : `${plural(j.imported, "imported item")}, ${plural(j.matched, "match", "matches")}${j.failed ? `, ${plural(j.failed, "failure")}` : ""}${j.review ? `, ${j.review} to review` : ""}`}
          </span>
        </span>
        <JobStateBadge state={j.state} waitingFor={j.waiting_for} />
        {!approve && j.finished_at && <span className="text-xs text-muted-foreground">{formatDateTime(j.finished_at)}</span>}
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
      </Link>
    </li>
  );
}

export function MigrationHome() {
  const canManage = useCanManage();
  const [everyone, setEveryone] = useState(false);
  const overview = useQuery({ queryKey: centerKeys.overview(everyone), queryFn: () => centerApi.overview(everyone), refetchInterval: 30_000 });

  if (overview.isPending) {
    return (
      <LoadingRegion label="Loading the Migration center">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (overview.isError) return <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />;
  const data = overview.data;
  const started = data.counts.active + data.counts.awaiting_approval + data.counts.completed + data.counts.completed_with_errors + data.counts.failed + data.counts.cancelled + data.counts.rolled_back > 0;
  const reviewTotal = data.reviews.open + data.reviews.deferred;
  const kinds = Object.entries(data.reviews.kinds) as [ReviewKind, number][];

  return (
    <div className="grid gap-6" data-testid="migration-overview">
      <div className="flex flex-wrap items-center gap-3">
        <Button asChild>
          <Link href="/migration/new">
            <Plus aria-hidden /> New migration
          </Link>
        </Button>
        {canManage && (
          <label className="ml-auto flex items-center gap-2 text-sm">
            <Switch checked={everyone} onCheckedChange={setEveryone} aria-label="Show everyone’s migrations" />
            Everyone’s migrations
          </label>
        )}
      </div>

      {!started && data.active.length === 0 ? (
        <EmptyState
          icon={ArrowRightLeft}
          title={everyone ? "Nobody has started a migration yet" : "You haven’t started a migration yet"}
          description="Bring playlists, likes, ratings and listening history from another app or server. You choose what to import, see a preview, and nothing is imported until you approve it. The other app is never changed."
          action={
            <Button asChild>
              <Link href="/migration/new">
                <Plus aria-hidden /> Start a migration
              </Link>
            </Button>
          }
        />
      ) : (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <StatTile label="In progress" value={data.counts.active} hint={data.counts.paused ? `${data.counts.paused} paused` : undefined} />
          <StatTile label="Waiting for approval" value={data.counts.awaiting_approval} />
          <StatTile label="Completed" value={data.counts.completed + data.counts.completed_with_errors} hint={data.counts.completed_with_errors ? `${data.counts.completed_with_errors} with problems` : undefined} />
          <StatTile label="To review" value={reviewTotal} hint={data.reviews.deferred ? `${data.reviews.deferred} for later` : undefined} />
        </div>
      )}

      {data.active.length > 0 && (
        <Section id="migration-active" title="In progress" action={<Link href="/migration/jobs" className="text-sm underline-offset-4 hover:underline">All active jobs</Link>}>
          <ul className="grid gap-3">
            {data.active.map((m) => (
              <ActiveJob key={m.job_id} m={m} />
            ))}
          </ul>
        </Section>
      )}

      {data.awaiting_approval.length > 0 && (
        <Section id="migration-approval" title="Waiting for approval" description="Look at what each migration would do and approve it. Nothing is imported before that.">
          <ul className="grid gap-2">
            {data.awaiting_approval.map((j) => (
              <SummaryRow key={j.job_id} j={j} approve />
            ))}
          </ul>
        </Section>
      )}

      {reviewTotal > 0 && (
        <Section id="migration-review" title="Review queue" action={<Link href="/migration/reviews" className="text-sm underline-offset-4 hover:underline">Open the queue</Link>}>
          <ul className="flex flex-wrap gap-2">
            {kinds.map(([kind, n]) => (
              <li key={kind}>
                <Link href={`/migration/reviews?kind=${kind}`} className="inline-flex items-center gap-2 rounded-full border px-3 py-1 text-sm outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
                  {REVIEW_KIND_LABELS[kind]} <span className="font-semibold tabular-nums">{n}</span>
                </Link>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {data.recent.length > 0 && (
        <Section id="migration-recent" title="Recent results" action={<Link href="/migration/history" className="text-sm underline-offset-4 hover:underline">History</Link>}>
          <ul className="grid gap-2">
            {data.recent.map((j) => (
              <SummaryRow key={j.job_id} j={j} />
            ))}
          </ul>
        </Section>
      )}

      <Section id="migration-sources" title="Sources and configurations">
        <p className="text-sm">
          <Link href="/migration/sources" className="underline-offset-4 hover:underline">
            {plural(data.sources.active, "connected source")}
          </Link>
          {data.sources.error ? `, ${plural(data.sources.error, "source")} with a problem` : ""}
          {" · "}
          <Link href="/migration/plans" className="underline-offset-4 hover:underline">
            {plural(data.plans.draft + data.plans.ready, "saved configuration")}
          </Link>
          {data.plans.draft ? ` (${data.plans.draft} unfinished)` : ""}
        </p>
      </Section>
    </div>
  );
}
